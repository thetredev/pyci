"""The fleet coordinator: a small web server that decides which runner runs a job and stores artifact zips.

Runners that watch the same repository all see every new commit. Each asks the coordinator to *claim* a job before it
runs it; the first claim wins, so a pipeline is spread over the fleet. Runners report how their jobs ended and the
others poll for that. Artifacts are the files jobs hand over between runners; the zips are stored as

    <data dir>/<runner>/<commit>/files/<tree>/<name>          the zip, not compressed
    <data dir>/<runner>/<commit>/files/<tree>/<name>.json     its metadata: files, sizes, size and hash of the zip

which is the layout of `builds_dir`. The state of claims lives in memory only; stored artifacts survive a restart.
There is no authentication: keep the coordinator on a trusted network.
"""

import json
import logging
import os
import re
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import unquote, urlsplit

from pyci.artifacts import describe
from pyci.constants import (
    ARTIFACT_SUFFIX_METADATA,
    COORDINATOR_CHUNK,
    COORDINATOR_MAX_BODY,
    COORDINATOR_MAX_UPLOAD,
    COORDINATOR_NAME_PATTERN,
    COORDINATOR_NEGOTIATION_TIMEOUT,
    COORDINATOR_ROUTE_ARTIFACTS,
    COORDINATOR_ROUTE_CLAIMS,
    COORDINATOR_ROUTE_LEAVE,
    COORDINATOR_ROUTE_RUN_FAILED,
    COORDINATOR_ROUTE_RUNNERS,
    COORDINATOR_ROUTE_RUNS,
    COORDINATOR_ROUTE_STATUS,
    COORDINATOR_STATE_RUNNING,
    COORDINATOR_STATE_UNCLAIMED,
    LOGGER_RUNNER,
    RUN_FILES_DIR,
    RUN_STATUS_FAILED,
    RUN_STATUS_SUCCESS,
)
from pyci.runner.members import Members, Negotiator, valid_listener

logger = logging.getLogger(LOGGER_RUNNER)
_NAME = re.compile(COORDINATOR_NAME_PATTERN)


@dataclass(slots=True)
class JobRecord:
    runner: str
    state: str = COORDINATOR_STATE_RUNNING
    tree: str = ""


@dataclass(slots=True)
class TreeRecord:
    """A job tree of a commit: `owner` runs all of it; `split` means jobs went to runners one by one instead."""

    owner: str | None = None
    split: bool = False
    negotiating: threading.Event | None = None  # set while a runner that lacks tags has the other runners asked


class CoordinatorState:
    """Who owns which job of which commit, how it ended, and which runs failed. Thread-safe."""

    def __init__(self, members: Negotiator | None = None) -> None:
        self._members = members
        self._lock = threading.Lock()
        self._jobs: dict[tuple[str, str], JobRecord] = {}
        self._trees: dict[tuple[str, str], TreeRecord] = {}
        self._failed_runs: set[str] = set()

    def claim(
        self,
        commit: str,
        job: str,
        runner: str,
        tree: str = "",
        covers: bool = False,
        tree_tags: tuple[str, ...] = (),
        repo: str = "",
    ) -> tuple[bool, str | None, bool]:
        """The first runner to claim a job owns it; claiming it again as the owner is fine.

        A job tree is kept on one runner where possible: the first claim in a tree by a runner that `covers` it (has
        the tags of all its jobs) makes that runner the tree's owner, and every other job of the tree is its, however
        early another runner asks. If the first claim comes from a runner that does not cover the tree, the other
        active runners that do are asked (`Members.ask`) and the first that accepts becomes the owner; if none does
        the tree is `split` and jobs go to whoever claims them first. Claims of that tree wait while the search runs,
        except those of a runner that covers the tree, which just takes it. Returns (granted, owner, whether the
        runner owns the whole tree).
        """
        waited = False
        while True:
            with self._lock:
                record = self._jobs.get((commit, job))
                group = self._trees.setdefault((commit, tree), TreeRecord()) if tree else None
                if record is not None:
                    granted = record.runner == runner
                    return granted, record.runner, granted and group is not None and group.owner == runner
                if group is None:
                    return self._grant(commit, job, runner, None)
                if group.owner is not None and group.owner != runner:
                    return False, group.owner, False  # the owner will claim it
                if group.owner == runner:
                    return self._grant(commit, job, runner, group)
                if group.split:  # jobs of it already run on different runners: per job from here on
                    return self._grant(commit, job, runner, group)
                if covers:  # nobody owns the tree yet, and this runner could run all of it
                    group.owner = runner
                    return self._grant(commit, job, runner, group)
                if waited or self._members is None:
                    group.split = True
                    return self._grant(commit, job, runner, group)
                event = group.negotiating
                searching = event is None
                if event is None:
                    event = group.negotiating = threading.Event()
            if not searching:
                event.wait(COORDINATOR_NEGOTIATION_TIMEOUT)
                waited = True
                continue
            chosen = self._members.ask(commit, tree, tree_tags, repo, runner)  # outside the lock: it is network I/O
            with self._lock:
                if group.owner is None and chosen is not None:
                    group.owner = chosen
                elif group.owner is None:
                    group.split = True
                taken = group.owner
                group.negotiating = None
            event.set()
            if chosen is not None and taken != chosen:
                self._members.release(chosen, commit)  # a runner that covers the tree took it meanwhile

    def _grant(self, commit: str, job: str, runner: str, group: TreeRecord | None) -> tuple[bool, str | None, bool]:
        self._jobs[(commit, job)] = JobRecord(runner)  # the caller holds the lock
        return True, runner, group is not None and group.owner == runner

    def finish(self, commit: str, job: str, runner: str, state: str, tree: str) -> bool:
        """Record how the owner's job ended; False if `runner` does not own the job."""
        with self._lock:
            record = self._jobs.get((commit, job))
            if record is None or record.runner != runner:
                return False
            record.state, record.tree = state, tree
            return True

    def fail_run(self, commit: str) -> None:
        with self._lock:
            self._failed_runs.add(commit)

    def status(self, commit: str, job: str) -> dict[str, Any]:
        with self._lock:
            record = self._jobs.get((commit, job))
            return {
                "state": record.state if record else COORDINATOR_STATE_UNCLAIMED,
                "runner": record.runner if record else None,
                "tree": record.tree if record else None,
                "run_failed": commit in self._failed_runs,
            }


class _Handler(BaseHTTPRequestHandler):
    server_version = "pyci-coordinator"
    state: ClassVar[CoordinatorState]
    members: ClassVar[Members]
    data_dir: ClassVar[Path]

    def log_message(self, format: str, *args: Any) -> None:
        logger.info("coordinator %s " + format, self.address_string(), *args)

    # -- helpers

    def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _error(self, status: HTTPStatus, message: str) -> None:
        self._json(status, {"error": message})

    def _parts(self) -> list[str]:
        return [unquote(part) for part in urlsplit(self.path).path.strip("/").split("/")]

    def _body_json(self) -> dict[str, Any] | None:
        length = int(self.headers.get("Content-Length") or 0)
        if length > COORDINATOR_MAX_BODY:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large")
            return None
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "the body must be JSON")
            return None
        if not isinstance(body, dict) or not all(isinstance(value, str) for value in body.values()):
            self._error(HTTPStatus.BAD_REQUEST, "the body must be a JSON object of strings")
            return None
        return body

    def _names_ok(self, *names: str) -> bool:
        if all(_NAME.fullmatch(name) for name in names):
            return True
        self._error(HTTPStatus.BAD_REQUEST, f"not a plain name: {[n for n in names if not _NAME.fullmatch(n)]}")
        return False

    def _artifact_path(self, parts: list[str]) -> Path | None:
        """`artifacts/<runner>/<commit>/files/<tree>/<name>` as a path inside the data dir, or None (answered)."""
        if len(parts) != 6 or parts[3] != RUN_FILES_DIR:
            self._error(HTTPStatus.NOT_FOUND, f"expected /artifacts/<runner>/<commit>/{RUN_FILES_DIR}/<tree>/<name>")
            return None
        runner, commit, _, tree, name = parts[1:]
        name_without_suffix = name.removesuffix(ARTIFACT_SUFFIX_METADATA)
        if not self._names_ok(runner, commit, tree, name_without_suffix):
            return None
        return self.data_dir / runner / commit / RUN_FILES_DIR / tree / name

    # -- routes

    def do_POST(self) -> None:
        parts = self._parts()
        body = self._body_json()
        if body is None:
            return
        if parts == [COORDINATOR_ROUTE_CLAIMS]:
            self._claim(body)
        elif parts == [COORDINATOR_ROUTE_STATUS]:
            self._finish(body)
        elif parts == [COORDINATOR_ROUTE_RUNNERS]:
            self._announce(body)
        elif len(parts) == 3 and parts[0] == COORDINATOR_ROUTE_RUNNERS and parts[2] == COORDINATOR_ROUTE_LEAVE:
            if self._names_ok(parts[1]):
                self.members.leave(parts[1])
                self._json(HTTPStatus.OK, {})
        elif len(parts) == 3 and parts[0] == COORDINATOR_ROUTE_RUNS and parts[2] == COORDINATOR_ROUTE_RUN_FAILED:
            if self._names_ok(parts[1]):
                self.state.fail_run(parts[1])
                self._json(HTTPStatus.OK, {})
        else:
            self._error(HTTPStatus.NOT_FOUND, f"no such route: POST {self.path}")

    def _announce(self, body: dict[str, str]) -> None:
        runner, url = body.get("runner", ""), body.get("url", "")
        if not self._names_ok(runner):
            return
        if not valid_listener(url):
            self._error(HTTPStatus.BAD_REQUEST, "url must be the http(s) address of the runner's listener")
            return
        tags = frozenset(tag for tag in body.get("tags", "").split(",") if tag)
        self.members.announce(runner, url, tags, body.get("repo", ""))
        self._json(HTTPStatus.OK, {})

    def _claim(self, body: dict[str, str]) -> None:
        commit, job, runner = (body.get(key, "") for key in ("commit", "job", "runner"))
        if self._names_ok(commit, job, runner):
            tree = body.get("tree", "")
            if tree and not self._names_ok(tree):
                return
            tree_tags = tuple(tag for tag in body.get("tree_tags", "").split(",") if tag)
            granted, owner, whole = self.state.claim(
                commit, job, runner, tree, body.get("covers") == "true", tree_tags, body.get("repo", "")
            )
            self._json(HTTPStatus.OK, {"granted": granted, "owner": owner, "tree_local": whole})

    def _finish(self, body: dict[str, str]) -> None:
        commit, job, runner, state, tree = (body.get(key, "") for key in ("commit", "job", "runner", "state", "tree"))
        if not self._names_ok(commit, job, runner):
            return
        if state not in (RUN_STATUS_SUCCESS, RUN_STATUS_FAILED):
            self._error(HTTPStatus.BAD_REQUEST, f"state must be {RUN_STATUS_SUCCESS!r} or {RUN_STATUS_FAILED!r}")
        elif not self.state.finish(commit, job, runner, state, tree):
            self._error(HTTPStatus.CONFLICT, f"runner {runner!r} does not own job {job!r} of {commit}")
        else:
            self._json(HTTPStatus.OK, {})

    def do_GET(self) -> None:
        parts = self._parts()
        if parts == [COORDINATOR_ROUTE_RUNNERS]:
            runners = [
                {"runner": member.name, "url": member.url, "tags": sorted(member.tags), "repo": member.repo}
                for member in self.members.active()
            ]
            self._json(HTTPStatus.OK, {"runners": runners})
        elif len(parts) == 3 and parts[0] == COORDINATOR_ROUTE_STATUS:
            if self._names_ok(parts[1], parts[2]):
                self._json(HTTPStatus.OK, self.state.status(parts[1], parts[2]))
        elif parts and parts[0] == COORDINATOR_ROUTE_ARTIFACTS:
            path = self._artifact_path(parts)
            if path is None:
                return
            if not path.is_file():
                self._error(HTTPStatus.NOT_FOUND, "no such artifact")
                return
            content_type = "application/json" if path.suffix == ARTIFACT_SUFFIX_METADATA else "application/zip"
            self._send(HTTPStatus.OK, path.read_bytes(), content_type)
        else:
            self._error(HTTPStatus.NOT_FOUND, f"no such route: GET {self.path}")

    def do_PUT(self) -> None:
        parts = self._parts()
        if not parts or parts[0] != COORDINATOR_ROUTE_ARTIFACTS:
            self._error(HTTPStatus.NOT_FOUND, f"no such route: PUT {self.path}")
            return
        path = self._artifact_path(parts)
        if path is None:
            return
        if path.suffix == ARTIFACT_SUFFIX_METADATA:
            self._error(HTTPStatus.BAD_REQUEST, f"artifact names must not end in {ARTIFACT_SUFFIX_METADATA}")
            return
        length = int(self.headers.get("Content-Length") or -1)
        if length < 0:
            self._error(HTTPStatus.LENGTH_REQUIRED, "Content-Length is required")
        elif length > COORDINATOR_MAX_UPLOAD:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, f"an artifact may have {COORDINATOR_MAX_UPLOAD} bytes")
        else:
            self._store(path, length)

    def _store(self, path: Path, length: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".upload-", delete=False) as upload:
            temporary = Path(upload.name)
            remaining = length
            while remaining:
                chunk = self.rfile.read(min(remaining, COORDINATOR_CHUNK))
                if not chunk:
                    break
                upload.write(chunk)
                remaining -= len(chunk)
        try:
            if remaining or not zipfile.is_zipfile(temporary):
                self._error(HTTPStatus.BAD_REQUEST, "the body must be a complete zip file")
                return
            metadata = describe(temporary)
            os.replace(temporary, path)
            Path(f"{path}{ARTIFACT_SUFFIX_METADATA}").write_text(json.dumps(metadata, indent=2))
            self._json(HTTPStatus.CREATED, metadata)
        finally:
            temporary.unlink(missing_ok=True)


def make_server(
    data_dir: Path, host: str, port: int, state: CoordinatorState | None = None, members: Members | None = None
) -> ThreadingHTTPServer:
    """A coordinator that stores artifacts in `data_dir`; call `serve_forever()` on it (port 0: any free port).

    `members` is the registry of active runners; it is also what `state` asks to find a runner for a tree, so a `state`
    that is passed in must have been built with the same `members`.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    members = members or Members()
    state = state or CoordinatorState(members)
    handler = type("Handler", (_Handler,), {"state": state, "members": members, "data_dir": data_dir.resolve()})
    return ThreadingHTTPServer((host, port), handler)


__all__ = ["CoordinatorState", "JobRecord", "make_server"]
