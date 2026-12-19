"""The coordinator's view of the runners that are there: who they are, what tags they have, how to ask them.

Runners announce themselves every `PRESENCE_INTERVAL` seconds (see `presence.py`); one that has not been heard of for
`PRESENCE_TTL_FACTOR` intervals is forgotten. When a runner that lacks tags of a job tree gets a job of it first, the
coordinator is only the messenger: it *offers* the tree to every active runner that watches the same repository and has
all the tags, over HTTP to each one's own listener, so they answer at once and not at their next poll. The first
runner that accepts gets the tree; the others are told to let go of the slot they held.
"""

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote, urlsplit

from pyci.constants import (
    COORDINATOR_OFFER_TIMEOUT,
    LOGGER_RUNNER,
    PRESENCE_INTERVAL,
    PRESENCE_ROUTE_OFFER,
    PRESENCE_ROUTE_RELEASE,
    PRESENCE_ROUTE_RUNNERS,
    PRESENCE_TTL_FACTOR,
)

logger = logging.getLogger(LOGGER_RUNNER)

type Post = Callable[[str, dict[str, str]], dict[str, Any] | None]


def post_json(url: str, body: dict[str, str]) -> dict[str, Any] | None:
    """POST a JSON object; the answer, or None if the runner cannot be reached or does not answer properly."""
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=COORDINATOR_OFFER_TIMEOUT) as response:
            answer = json.loads(response.read() or b"{}")
    except (OSError, ValueError) as error:
        logger.warning("Could not reach %s: %s", url, error)
        return None
    return answer if isinstance(answer, dict) else None


class Negotiator(Protocol):
    """What the coordinator's claims need to find a runner for a tree: `Members` is the real one."""

    def ask(self, commit: str, tree: str, tree_tags: tuple[str, ...], repo: str, requester: str) -> str | None: ...

    def release(self, name: str, commit: str) -> None: ...


@dataclass(slots=True)
class Member:
    name: str
    url: str  # where the runner's listener is
    tags: frozenset[str]
    repo: str  # which repository and branch it watches
    last_seen: float


class Members:
    """The active runners. Thread-safe."""

    def __init__(
        self,
        ttl: float = PRESENCE_INTERVAL * PRESENCE_TTL_FACTOR,
        clock: Callable[[], float] = time.monotonic,
        post: Post = post_json,
    ) -> None:
        self._ttl = ttl
        self._clock = clock
        self._post = post
        self._lock = threading.Lock()
        self._members: dict[str, Member] = {}

    def announce(self, name: str, url: str, tags: frozenset[str], repo: str) -> None:
        """A runner says it is there (again)."""
        with self._lock:
            self._members[name] = Member(name, url.rstrip("/"), tags, repo, self._clock())

    def leave(self, name: str) -> None:
        with self._lock:
            self._members.pop(name, None)

    def active(self) -> list[Member]:
        with self._lock:
            now = self._clock()
            for name in [name for name, member in self._members.items() if now - member.last_seen > self._ttl]:
                del self._members[name]
            return list(self._members.values())

    def _runner_url(self, member: Member, route: str) -> str:
        return f"{member.url}/{PRESENCE_ROUTE_RUNNERS}/{quote(member.name, safe='')}/{route}"

    def ask(self, commit: str, tree: str, tree_tags: tuple[str, ...], repo: str, requester: str) -> str | None:
        """Offer a tree to every other active runner of `repo` that has all `tree_tags`; the first to accept, if any."""
        wanted = frozenset(tree_tags)
        candidates = [
            member
            for member in self.active()
            if member.name != requester and member.repo == repo and member.tags >= wanted
        ]
        if not candidates:
            return None
        offer = {"commit": commit, "tree": tree, "tree_tags": ",".join(tree_tags)}
        with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
            answers = list(pool.map(lambda m: self._post(self._runner_url(m, PRESENCE_ROUTE_OFFER), offer), candidates))
        accepted = [m.name for m, answer in zip(candidates, answers, strict=True) if answer and answer.get("accepted")]
        for name in accepted[1:]:
            self.release(name, commit)
        return accepted[0] if accepted else None

    def release(self, name: str, commit: str) -> None:
        """Tell a runner that accepted an offer that the tree went elsewhere."""
        with self._lock:
            member = self._members.get(name)
        if member is not None:
            self._post(self._runner_url(member, PRESENCE_ROUTE_RELEASE), {"commit": commit})


def valid_listener(url: str) -> bool:
    """Only plain http(s) listeners are accepted: the coordinator will POST to this address."""
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.hostname)
