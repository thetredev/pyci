"""The runner's side of the fleet: `CoordinatorClient` talks to the coordinator (see coordinator.py).

It is the `Dispatcher` (claim a job, wait for one another runner owns, report how one ended) and the
`ArtifactTransport` (upload and download artifact zips) of one runner on one commit.
"""

import json
import shutil
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pyci.artifacts import ArtifactTransport
from pyci.constants import (
    COORDINATOR_POLL_INTERVAL,
    COORDINATOR_REQUEST_TIMEOUT,
    COORDINATOR_ROUTE_ARTIFACTS,
    COORDINATOR_ROUTE_CLAIMS,
    COORDINATOR_ROUTE_RUN_FAILED,
    COORDINATOR_ROUTE_RUNS,
    COORDINATOR_ROUTE_STATUS,
    COORDINATOR_STATE_UNCLAIMED,
    COORDINATOR_WAIT_TIMEOUT,
    ENV_COORDINATOR,
    ENV_LIST_SEPARATOR,
    ENV_REPO,
    ENV_RUNNER_NAME,
    ENV_RUNNER_TAGS,
    RUN_FILES_DIR,
    RUN_STATUS_FAILED,
    RUN_STATUS_SUCCESS,
)
from pyci.dependency import NeedState
from pyci.dispatch import Dispatcher, StandaloneDispatcher


class CoordinatorError(Exception):
    """The coordinator could not be reached or refused a request."""


def _segment(value: str) -> str:
    return quote(value, safe="")


class CoordinatorClient:
    def __init__(
        self,
        url: str,
        runner: str,
        commit: str,
        tags: Collection[str] = (),
        *,
        poll_interval: float = COORDINATOR_POLL_INTERVAL,
        wait_timeout: float = COORDINATOR_WAIT_TIMEOUT,
        request_timeout: float = COORDINATOR_REQUEST_TIMEOUT,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        repo: str = "",
    ) -> None:
        self.repo = repo  # which repository and branch the runner watches, so the right runners are asked
        self._url = url.rstrip("/")
        self.runner = runner
        self.commit = commit
        self.tags = frozenset(tags)
        self._poll_interval = poll_interval
        self._wait_timeout = wait_timeout
        self._request_timeout = request_timeout
        self._sleep = sleep
        self._clock = clock
        self._owned_trees: set[str] = set()  # trees whose jobs all run on this runner

    # -- HTTP

    def _open(self, request: urllib.request.Request) -> Any:
        try:
            return urllib.request.urlopen(request, timeout=self._request_timeout)
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")
            raise CoordinatorError(f"{request.get_method()} {request.full_url}: {error.code} {detail}") from error
        except OSError as error:
            raise CoordinatorError(f"{request.get_method()} {request.full_url}: {error}") from error

    def _json(self, method: str, path: str, body: dict[str, str] | None = None) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
        request = urllib.request.Request(f"{self._url}/{path}", data=data, method=method)
        with self._open(request) as response:
            return json.loads(response.read() or b"{}")

    # -- Dispatcher

    def claim(self, job: str, tags: tuple[str, ...], tree: str = "", tree_tags: tuple[str, ...] = ()) -> bool:
        """Claim `job` if this runner has all its tags; otherwise leave it to a runner that has.

        A runner that has the tags of the whole tree says so: the coordinator then gives it every job of the tree.
        """
        if not self.tags.issuperset(tags):
            return False
        body = {"commit": self.commit, "job": job, "runner": self.runner, "tree": tree, "repo": self.repo}
        body["tree_tags"] = ",".join(tree_tags)
        body["covers"] = "true" if self.tags.issuperset(tree_tags) else "false"
        answer = self._json("POST", COORDINATOR_ROUTE_CLAIMS, body)
        if answer.get("tree_local") and tree:
            self._owned_trees.add(tree)
        return bool(answer["granted"])

    def owns_tree(self, tree: str) -> bool:
        return tree in self._owned_trees

    def _status(self, job: str) -> dict[str, Any]:
        return self._json("GET", f"{COORDINATOR_ROUTE_STATUS}/{_segment(self.commit)}/{_segment(job)}")

    def wait(self, job: str) -> NeedState | None:
        """Poll until the owner of `job` reported its end. If the run failed elsewhere and nobody took `job`: failed."""
        deadline = self._clock() + self._wait_timeout
        while True:
            status = self._status(job)
            if status["state"] == RUN_STATUS_SUCCESS:
                return NeedState.SUCCESS
            if status["state"] == RUN_STATUS_FAILED:
                return NeedState.FAILED
            if status["state"] == COORDINATOR_STATE_UNCLAIMED and status["run_failed"]:
                return NeedState.FAILED
            if self._clock() >= deadline:
                raise TimeoutError(f"job {job!r} did not end within {self._wait_timeout:g}s ({status['state']})")
            self._sleep(self._poll_interval)

    def report(self, job: str, state: NeedState, tree: str) -> None:
        body = {"commit": self.commit, "job": job, "runner": self.runner, "state": state.value, "tree": tree}
        self._json("POST", COORDINATOR_ROUTE_STATUS, body)

    def fail_run(self) -> None:
        """Tell the runners that wait for jobs nobody took that this run failed."""
        self._json("POST", f"{COORDINATOR_ROUTE_RUNS}/{_segment(self.commit)}/{COORDINATOR_ROUTE_RUN_FAILED}")

    # -- ArtifactTransport

    def _artifact_url(self, runner: str, tree: str, name: str) -> str:
        parts = [COORDINATOR_ROUTE_ARTIFACTS, runner, self.commit, RUN_FILES_DIR, tree, name]
        return f"{self._url}/" + "/".join(_segment(part) for part in parts)

    def upload(self, job: str, tree: str, name: str, source: Path) -> None:
        with source.open("rb") as handle:
            headers = {"Content-Length": str(source.stat().st_size), "Content-Type": "application/zip"}
            request = urllib.request.Request(
                self._artifact_url(self.runner, tree, name), data=handle, method="PUT", headers=headers
            )
            with self._open(request):
                pass

    def download(self, job: str, name: str, destination: Path) -> None:
        status = self._status(job)
        if status["state"] != RUN_STATUS_SUCCESS:
            raise CoordinatorError(f"job {job!r} has not succeeded ({status['state']}), so it has no artifacts")
        request = urllib.request.Request(self._artifact_url(status["runner"], status["tree"], name))
        try:
            with self._open(request) as response, destination.open("wb") as sink:
                shutil.copyfileobj(response, sink)
        except CoordinatorError as error:
            if " 404 " in str(error):
                raise FileNotFoundError(f"job {job!r} published no artifact {name!r}") from error
            raise


def coordination_from_environment(
    environment: Mapping[str, str], commit: str
) -> tuple[Dispatcher | None, ArtifactTransport | None]:
    """The dispatcher and artifact transport of the runner that started this process, from the variables its
    executor sets: (None, None) outside a runner, a lone runner's tag check without a coordinator."""
    name = environment.get(ENV_RUNNER_NAME)
    if name is None:
        return None, None
    tags = [tag for tag in environment.get(ENV_RUNNER_TAGS, "").split(ENV_LIST_SEPARATOR) if tag]
    url = environment.get(ENV_COORDINATOR)
    if not url:
        return StandaloneDispatcher(tags), None
    client = CoordinatorClient(url, name, commit, tags, repo=environment.get(ENV_REPO, ""))
    return client, client
