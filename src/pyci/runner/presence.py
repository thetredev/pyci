"""A runner process that is there for the fleet: it announces itself to the coordinator and answers its offers.

`pyci-runner run` normally only *pulls*: it polls the repository every `check_interval` seconds. When the coordinator
needs to find a runner for a job tree it cannot wait for that, so with `listen` set in `config.toml` the process also
*listens*: it announces itself (runner names, tags, the repository it watches and where it listens) every
`PRESENCE_INTERVAL` seconds, and the coordinator POSTs an offer to `<advertise>/runners/<name>/offer`. The answer is
immediate and independent of the polling. A runner accepts if it has all the tags and a free slot (`concurrent` counts
runs); it keeps the slot for the commit, wakes its poller so the run starts now, and gives the slot back when the run
starts, when the coordinator says the tree went elsewhere, or after `PRESENCE_RESERVATION_TTL` seconds.
"""

import hashlib
import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar
from urllib.parse import unquote, urlsplit

from pyci.constants import (
    COORDINATOR_OFFER_TIMEOUT,
    COORDINATOR_ROUTE_LEAVE,
    COORDINATOR_ROUTE_RUNNERS,
    ENV_LIST_SEPARATOR,
    LOGGER_RUNNER,
    PRESENCE_INTERVAL,
    PRESENCE_RESERVATION_TTL,
    PRESENCE_ROUTE_OFFER,
    PRESENCE_ROUTE_RELEASE,
    PRESENCE_ROUTE_RUNNERS,
)
from pyci.runner.config import Config

logger = logging.getLogger(LOGGER_RUNNER)


def repo_key(url: str, branch: str) -> str:
    """Identifies the repository and branch a runner watches without revealing credentials in its URL."""
    parts = urlsplit(url)
    if parts.hostname:  # drop `user:password@`
        netloc = parts.hostname + (f":{parts.port}" if parts.port else "")
        url = parts._replace(netloc=netloc).geturl()
    return hashlib.sha256(f"{url}\n{branch}".encode()).hexdigest()


class Availability:
    """How many runs this process can still take: `concurrent` slots, minus running runs and promised slots."""

    def __init__(
        self, capacity: int, ttl: float = PRESENCE_RESERVATION_TTL, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._capacity = capacity
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._running = 0
        self._reserved: dict[str, float] = {}  # commit -> when the promise runs out

    def _expire(self) -> None:
        now = self._clock()
        for commit in [commit for commit, until in self._reserved.items() if until <= now]:
            del self._reserved[commit]

    def started(self, commit: str) -> None:
        """A run starts: it now counts as running and a slot promised for its commit is used up."""
        with self._lock:
            self._running += 1
            self._reserved.pop(commit, None)

    def finished(self) -> None:
        with self._lock:
            self._running -= 1

    def reserve(self, commit: str) -> bool:
        """Promise a slot for `commit` (asking again for the same commit is fine); False if there is none."""
        with self._lock:
            self._expire()
            if commit in self._reserved or self._running + len(self._reserved) < self._capacity:
                self._reserved[commit] = self._clock() + self._ttl
                return True
            return False

    def release(self, commit: str) -> None:
        with self._lock:
            self._reserved.pop(commit, None)


class Responder:
    """Decides on the coordinator's offers for the runners of one config."""

    def __init__(self, config: Config, availability: Availability, wake: Callable[[], None]) -> None:
        self._runners = {runner.name: runner for runner in config.runners}
        self._availability = availability
        self._wake = wake

    def offer(self, name: str, commit: str, tree_tags: tuple[str, ...]) -> dict[str, Any]:
        runner = self._runners.get(name)
        if runner is None:
            return {"accepted": False, "reason": "unknown runner"}
        if not set(runner.tags) >= set(tree_tags):
            return {"accepted": False, "reason": "missing tags"}
        if not self._availability.reserve(commit):
            return {"accepted": False, "reason": "busy"}
        self._wake()  # start the run for this commit now instead of at the next check
        return {"accepted": True}

    def release(self, commit: str) -> None:
        self._availability.release(commit)


class _Handler(BaseHTTPRequestHandler):
    server_version = "pyci-runner"
    responder: ClassVar[Responder]

    def log_message(self, format: str, *args: Any) -> None:
        logger.info("runner listener %s " + format, self.address_string(), *args)

    def _reply(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        parts = [unquote(part) for part in urlsplit(self.path).path.strip("/").split("/")]
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 64 * 1024)) or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict) or len(parts) != 3 or parts[0] != PRESENCE_ROUTE_RUNNERS:
            self._reply(HTTPStatus.BAD_REQUEST, {"error": "expected POST /runners/<name>/offer|release with JSON"})
            return
        commit = str(body.get("commit", ""))
        if parts[2] == PRESENCE_ROUTE_OFFER:
            tags = tuple(tag for tag in str(body.get("tree_tags", "")).split(ENV_LIST_SEPARATOR) if tag)
            self._reply(HTTPStatus.OK, self.responder.offer(parts[1], commit, tags))
        elif parts[2] == PRESENCE_ROUTE_RELEASE:
            self.responder.release(commit)
            self._reply(HTTPStatus.OK, {})
        else:
            self._reply(HTTPStatus.NOT_FOUND, {"error": f"no such route: POST {self.path}"})


def make_listener(host: str, port: int, responder: Responder) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), type("Handler", (_Handler,), {"responder": responder}))


def _post(url: str, body: dict[str, str]) -> bool:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=COORDINATOR_OFFER_TIMEOUT):
            return True
    except OSError as error:
        logger.warning("Could not reach the coordinator at %s: %s", url, error)
        return False


class Presence:
    """The listener and the announcements of one `pyci-runner run`; `start()` it, `stop()` it when done."""

    def __init__(
        self, config: Config, availability: Availability, wake: Callable[[], None], interval: float = PRESENCE_INTERVAL
    ) -> None:
        assert config.coordinator and config.listen
        self._config = config
        self._interval = interval
        host, _, port = config.listen.rpartition(":")
        self._server = make_listener(host or "127.0.0.1", int(port), Responder(config, availability, wake))
        bound = self._server.server_address
        self.url = (config.advertise or f"http://{config.listen}").rstrip("/")
        if not config.advertise and int(port) == 0:
            self.url = f"http://{bound[0]}:{bound[1]}"  # an ephemeral port: only known now
        self._stop = threading.Event()
        self._started = False
        self._threads = [
            threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True),
            threading.Thread(target=self._announce_forever, daemon=True),
        ]

    def announce(self) -> None:
        """Tell the coordinator about every runner of this process."""
        assert self._config.coordinator
        for runner in self._config.runners:
            body = {
                "runner": runner.name,
                "url": self.url,
                "tags": ENV_LIST_SEPARATOR.join(runner.tags),
                "repo": repo_key(runner.url, runner.branch),
            }
            _post(f"{self._config.coordinator.rstrip('/')}/{COORDINATOR_ROUTE_RUNNERS}", body)

    def _announce_forever(self) -> None:
        while not self._stop.is_set():
            self.announce()
            self._stop.wait(self._interval)

    def start(self) -> None:
        self._started = True
        for thread in self._threads:
            thread.start()
        logger.info("Listening for the coordinator's offers, announced as %s", self.url)

    def stop(self) -> None:
        self._stop.set()
        assert self._config.coordinator
        for runner in self._config.runners:  # leave at once instead of being forgotten after the TTL
            _post(
                f"{self._config.coordinator.rstrip('/')}/{COORDINATOR_ROUTE_RUNNERS}/{runner.name}/{COORDINATOR_ROUTE_LEAVE}",
                {},
            )
        if self._started:  # `shutdown` waits for `serve_forever`, which only runs after `start`
            self._server.shutdown()
        self._server.server_close()
