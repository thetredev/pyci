import http.client
import json
import socket
import threading
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from pyci import Context, NeedState, Registry
from pyci.artifacts import pack
from pyci.constants import (
    COORDINATOR_MAX_BODY,
    COORDINATOR_MAX_UPLOAD,
    COORDINATOR_ROUTE_ARTIFACTS,
    COORDINATOR_ROUTE_CLAIMS,
    ENV_COORDINATOR,
    ENV_RUNNER_NAME,
    ENV_RUNNER_TAGS,
    RUN_FILES_DIR,
)
from pyci.dispatch import NoRunnerError, RemoteJobError, StandaloneDispatcher
from pyci.files import FileStore
from pyci.runner.coordination import CoordinatorClient, CoordinatorError, coordination_from_environment
from pyci.runner.coordinator import CoordinatorState
from tests.runner.fleet import COMMIT, Coordinator


def make_zip(tmp_path: Path, name: str = "abc.zip", **files: str) -> Path:
    store = FileStore(tmp_path / "src" / "tree-x")
    for file_name, text in (files or {"abc.txt": "test"}).items():
        with store.open(file_name, "w") as handle:
            handle.write(text)
    archive = tmp_path / name
    pack(store, list(files or ["abc.txt"]), archive)
    return archive


def raw(coordinator: Coordinator, method: str, path: str, body: bytes | None = None) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection(coordinator.host, coordinator.port, timeout=5)
    try:
        connection.request(method, path, body=body)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


# -- claims and outcomes


def test_the_first_claim_wins_and_the_owner_can_claim_again(coordinator: Coordinator) -> None:
    first, second = coordinator.client("runner-01"), coordinator.client("runner-02")
    assert first.claim("x", ())
    assert not second.claim("x", ())
    assert first.claim("x", ())
    assert second.claim("y", ())


def test_a_runner_without_the_tags_does_not_claim(coordinator: Coordinator) -> None:
    client = coordinator.client("runner-01", ("docker-01",))
    assert not client.claim("x", ("docker-02",))
    assert not client.claim("x", ("docker-01", "gpu"))
    assert coordinator.state.status(COMMIT, "x")["state"] == "unclaimed"
    assert client.claim("x", ("docker-01",))


def test_wait_returns_what_the_owner_reported(coordinator: Coordinator) -> None:
    owner, waiter = coordinator.client("runner-01"), coordinator.client("runner-02")
    assert owner.claim("x", ())
    assert owner.claim("y", ())
    owner.report("x", NeedState.SUCCESS, "tree-x")
    owner.report("y", NeedState.FAILED, "tree-y")
    assert waiter.wait("x") is NeedState.SUCCESS
    assert waiter.wait("y") is NeedState.FAILED


def test_wait_polls_until_the_owner_reports(coordinator: Coordinator) -> None:
    owner = coordinator.client("runner-01")
    owner.claim("x", ())
    polls: list[float] = []

    def sleep(seconds: float) -> None:
        polls.append(seconds)
        if len(polls) == 2:
            owner.report("x", NeedState.SUCCESS, "tree-x")

    waiter = coordinator.client("runner-02", poll_interval=0.5, sleep=sleep)
    assert waiter.wait("x") is NeedState.SUCCESS
    assert polls == [0.5, 0.5]


def test_wait_for_a_job_nobody_took_in_a_failed_run_is_failed(coordinator: Coordinator) -> None:
    coordinator.client("runner-01").fail_run()
    assert coordinator.client("runner-02").wait("x") is NeedState.FAILED


def test_wait_gives_up_after_the_timeout(coordinator: Coordinator) -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    waiter = coordinator.client("runner-02", poll_interval=1.0, wait_timeout=3.0, sleep=sleep, clock=lambda: now[0])
    with pytest.raises(TimeoutError, match=r"did not end within 3s \(unclaimed\)"):
        waiter.wait("x")
    assert now[0] == 3.0


def test_only_the_owner_reports_a_job(coordinator: Coordinator) -> None:
    coordinator.client("runner-01").claim("x", ())
    with pytest.raises(CoordinatorError, match="409"):
        coordinator.client("runner-02").report("x", NeedState.SUCCESS, "tree-x")
    with pytest.raises(CoordinatorError, match="409"):
        coordinator.client("runner-02").report("unclaimed", NeedState.SUCCESS, "tree-x")


def test_an_unreachable_coordinator_is_a_coordinator_error(coordinator: Coordinator) -> None:
    client = CoordinatorClient("http://127.0.0.1:1", "runner-01", COMMIT)
    with pytest.raises(CoordinatorError, match=r"127\.0\.0\.1:1"):
        client.claim("x", ())


# -- artifacts


def test_an_artifact_travels_from_one_runner_to_another(coordinator: Coordinator, tmp_path: Path) -> None:
    producer, consumer = coordinator.client("runner-01"), coordinator.client("runner-02")
    producer.claim("x", ())
    archive = make_zip(tmp_path)
    producer.upload("x", "tree-x", "abc.zip", archive)
    producer.report("x", NeedState.SUCCESS, "tree-x")

    stored = coordinator.data_dir / "runner-01" / COMMIT / RUN_FILES_DIR / "tree-x" / "abc.zip"
    assert stored.read_bytes() == archive.read_bytes()
    metadata = json.loads(Path(f"{stored}.json").read_text())
    assert metadata["files"] == [{"name": "abc.txt", "size": 4}]
    assert metadata["size"] == archive.stat().st_size

    downloaded = tmp_path / "downloaded.zip"
    consumer.download("x", "abc.zip", downloaded)
    assert downloaded.read_bytes() == archive.read_bytes()
    with zipfile.ZipFile(downloaded) as opened:
        assert {info.compress_type for info in opened.infolist()} == {zipfile.ZIP_STORED}


def test_the_metadata_is_served_beside_the_zip(coordinator: Coordinator, tmp_path: Path) -> None:
    producer = coordinator.client("runner-01")
    producer.upload("x", "tree-x", "abc.zip", make_zip(tmp_path))
    status, body = raw(
        coordinator, "GET", f"/{COORDINATOR_ROUTE_ARTIFACTS}/runner-01/{COMMIT}/files/tree-x/abc.zip.json"
    )
    assert status == 200
    assert json.loads(body)["files"] == [{"name": "abc.txt", "size": 4}]


def test_a_download_needs_a_job_that_succeeded_and_an_artifact_it_published(
    coordinator: Coordinator, tmp_path: Path
) -> None:
    producer, consumer = coordinator.client("runner-01"), coordinator.client("runner-02")
    destination = tmp_path / "d.zip"
    with pytest.raises(CoordinatorError, match="has not succeeded"):
        consumer.download("x", "abc.zip", destination)
    producer.claim("x", ())
    producer.report("x", NeedState.SUCCESS, "tree-x")
    with pytest.raises(FileNotFoundError, match=r"published no artifact 'abc\.zip'"):
        consumer.download("x", "abc.zip", destination)


def test_a_download_with_an_unusable_name_is_an_error_not_a_missing_file(
    coordinator: Coordinator, tmp_path: Path
) -> None:
    producer = coordinator.client("runner-01")
    producer.claim("x", ())
    producer.report("x", NeedState.SUCCESS, "tree-x")
    with pytest.raises(CoordinatorError, match="400"):
        coordinator.client("runner-02").download("x", "../escape.zip", tmp_path / "d.zip")


def test_uploads_must_be_complete_zips_with_plain_names(coordinator: Coordinator, tmp_path: Path) -> None:
    client = coordinator.client("runner-01")
    not_a_zip = tmp_path / "plain.zip"
    not_a_zip.write_text("not a zip")
    with pytest.raises(CoordinatorError, match="400"):
        client.upload("x", "tree-x", "abc.zip", not_a_zip)
    with pytest.raises(CoordinatorError, match="400"):
        client.upload("x", "tree-x", "../escape.zip", make_zip(tmp_path))
    with pytest.raises(CoordinatorError, match="400"):
        client.upload("x", "tree-x", "abc.json", make_zip(tmp_path))
    assert not any(coordinator.data_dir.rglob("*.zip"))
    assert not any(coordinator.data_dir.rglob(".upload-*"))


def test_a_truncated_upload_is_rejected(coordinator: Coordinator) -> None:
    with socket.create_connection((coordinator.host, coordinator.port), timeout=5) as connection:
        path = f"/{COORDINATOR_ROUTE_ARTIFACTS}/runner-01/{COMMIT}/files/tree-x/abc.zip"
        connection.sendall(f"PUT {path} HTTP/1.0\r\nContent-Length: 100\r\n\r\nPK".encode())
        connection.shutdown(socket.SHUT_WR)
        assert b" 400 " in connection.recv(4096).split(b"\r\n")[0] + b" "
    assert not any(coordinator.data_dir.rglob(".upload-*"))


def test_uploads_need_a_length_and_may_not_be_huge(coordinator: Coordinator) -> None:
    path = f"/{COORDINATOR_ROUTE_ARTIFACTS}/runner-01/{COMMIT}/files/tree-x/abc.zip"
    for headers, expected in [("", b" 411 "), (f"Content-Length: {COORDINATOR_MAX_UPLOAD + 1}\r\n", b" 413 ")]:
        with socket.create_connection((coordinator.host, coordinator.port), timeout=5) as connection:
            connection.sendall(f"PUT {path} HTTP/1.0\r\n{headers}\r\n".encode())
            assert expected in connection.recv(4096).split(b"\r\n")[0] + b" "


# -- the protocol's edges


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("GET", "/nope", 404),
        ("POST", "/nope", 404),
        ("PUT", "/nope", 404),
        ("GET", f"/{COORDINATOR_ROUTE_ARTIFACTS}/short", 404),
        ("GET", f"/{COORDINATOR_ROUTE_ARTIFACTS}/r/c/wrong/tree-x/a.zip", 404),
        ("GET", f"/{COORDINATOR_ROUTE_ARTIFACTS}/r/c/files/tree-x/a.zip", 404),
        ("GET", f"/{COORDINATOR_ROUTE_ARTIFACTS}/r/c/files/tree-x/%2E%2E", 400),
        ("GET", f"/{COORDINATOR_ROUTE_ARTIFACTS}/r/c/files/%2E%2E%2Fx/a.zip", 400),
        ("GET", "/status/c/..", 400),
        ("POST", "/runs/.x/failed", 400),
    ],
)
def test_unknown_and_unsafe_requests_are_refused(
    coordinator: Coordinator, method: str, path: str, expected: int
) -> None:
    body = b"{}" if method == "POST" else None
    assert raw(coordinator, method, path, body)[0] == expected


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[1]", b'{"commit": 1}', b'{"commit": "c", "job": "..", "runner": "r"}', b'{"commit": "c"}'],
)
def test_malformed_claims_are_refused(coordinator: Coordinator, body: bytes) -> None:
    assert raw(coordinator, "POST", f"/{COORDINATOR_ROUTE_CLAIMS}", body)[0] == 400


def test_a_report_for_a_bad_name_is_refused(coordinator: Coordinator) -> None:
    body = json.dumps({"commit": COMMIT, "job": "..", "runner": "runner-01", "state": "success", "tree": "t"}).encode()
    assert raw(coordinator, "POST", "/status", body)[0] == 400


def test_a_report_needs_a_real_state_and_the_body_is_limited(coordinator: Coordinator) -> None:
    coordinator.client("runner-01").claim("x", ())
    body = json.dumps({"commit": COMMIT, "job": "x", "runner": "runner-01", "state": "maybe", "tree": "t"}).encode()
    assert raw(coordinator, "POST", "/status", body)[0] == 400
    assert raw(coordinator, "POST", "/status", b"x" * (COORDINATOR_MAX_BODY + 1))[0] == 413
    request = urllib.request.Request(f"{coordinator.url}/status/{COMMIT}/x")
    with urllib.request.urlopen(request, timeout=5) as response:
        assert json.load(response)["runner"] == "runner-01"


# -- configuration from the environment


def test_coordination_from_the_environment() -> None:
    assert coordination_from_environment({}, COMMIT) == (None, None)
    dispatcher, transport = coordination_from_environment({ENV_RUNNER_NAME: "r", ENV_RUNNER_TAGS: "a,b,"}, COMMIT)
    assert isinstance(dispatcher, StandaloneDispatcher)
    assert transport is None
    environment = {ENV_RUNNER_NAME: "r", ENV_RUNNER_TAGS: "a,b", ENV_COORDINATOR: "http://c:1/"}
    dispatcher, transport = coordination_from_environment(environment, COMMIT)
    assert isinstance(dispatcher, CoordinatorClient)
    assert dispatcher is transport
    assert (dispatcher.runner, dispatcher.commit, dispatcher.tags) == ("r", COMMIT, frozenset({"a", "b"}))


# -- a pipeline over two runners


def pipeline(ran: list[str], fail_x: bool = False) -> Registry:
    """The pipeline of the spec: x on runner-01 publishes a file, y on runner-02 takes it."""
    registry = Registry()

    @registry.job.tags("docker-01").artifacts({"abc.zip": ["abc.txt"]})
    def x(ctx: Context) -> None:
        ran.append("x")
        if fail_x:
            raise RuntimeError("x broke")
        with ctx.files.open("abc.txt", "w") as handle:
            handle.write("test")

    @registry.job.needs(x).artifacts({"abc.zip": ["abc.txt"]}).tags("docker-02")
    def y(ctx: Context) -> None:
        ran.append("y")
        with ctx.files.open("abc.txt", "r") as handle:
            ran.append(handle.read())

    return registry


def run_runner(
    coordinator: Coordinator, tmp_path: Path, name: str, tags: tuple[str, ...], ran: list[str], fail_x: bool = False
) -> Callable[[], int]:
    client = coordinator.client(name, tags)
    context = Context(
        repo_path=tmp_path, commit=COMMIT, file_store=FileStore(tmp_path / name / "files" / f"tree-{name}")
    )
    registry = pipeline(ran, fail_x)
    return lambda: registry.run_jobs(context, dispatcher=client, artifacts=client)


def in_threads(*runs: Callable[[], int]) -> list[int | BaseException]:
    results: list[int | BaseException] = [0] * len(runs)

    def target(index: int) -> None:
        try:
            results[index] = runs[index]()
        except BaseException as error:  # reported to the test
            results[index] = error

    threads = [threading.Thread(target=target, args=(index,)) for index in range(len(runs))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


def test_two_runners_split_a_pipeline_and_hand_over_a_file(coordinator: Coordinator, tmp_path: Path) -> None:
    ran_1: list[str] = []
    ran_2: list[str] = []
    results = in_threads(
        run_runner(coordinator, tmp_path, "runner-01", ("docker-01",), ran_1),
        run_runner(coordinator, tmp_path, "runner-02", ("docker-02",), ran_2),
    )
    assert results == [2, 2]  # both runs complete: each ran one job and saw the other succeed
    assert ran_1 == ["x"]
    assert ran_2 == ["y", "test"]  # y read the file x wrote on the other runner


def test_a_failure_on_one_runner_fails_the_other_runs_too(coordinator: Coordinator, tmp_path: Path) -> None:
    ran_1: list[str] = []
    ran_2: list[str] = []
    results = in_threads(
        run_runner(coordinator, tmp_path, "runner-01", ("docker-01",), ran_1, fail_x=True),
        run_runner(coordinator, tmp_path, "runner-02", ("docker-02",), ran_2),
    )
    assert isinstance(results[0], RuntimeError)
    assert isinstance(results[1], RemoteJobError)
    assert ran_1 == ["x"]
    assert ran_2 == []  # y never started: x failed on the other runner


def test_an_untagged_job_runs_on_exactly_one_runner(coordinator: Coordinator, tmp_path: Path) -> None:
    ran: list[str] = []

    def build() -> Registry:
        registry = Registry()

        @registry.job
        def z(ctx: Context) -> None:
            ran.append("z")

        return registry

    def runner(name: str) -> Callable[[], int]:
        client = coordinator.client(name)
        context = Context(repo_path=tmp_path, commit=COMMIT, file_store=FileStore(tmp_path / name / "files" / "tree-z"))
        registry = build()
        return lambda: registry.run_jobs(context, dispatcher=client)

    assert in_threads(runner("runner-01"), runner("runner-02")) == [1, 1]
    assert ran == ["z"]


def test_a_job_no_runner_can_take_waits_and_times_out(coordinator: Coordinator, tmp_path: Path) -> None:
    registry = Registry()

    @registry.job.tags("gpu")
    def x(ctx: Context) -> None: ...

    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    client = coordinator.client("runner-01", ("docker-01",), wait_timeout=5.0, sleep=sleep, clock=lambda: now[0])
    context = Context(repo_path=tmp_path, commit=COMMIT, file_store=FileStore(tmp_path / "files" / "tree-x"))
    with pytest.raises(TimeoutError, match="did not end"):
        registry.run_jobs(context, dispatcher=client)


def test_the_standalone_dispatcher_refuses_what_the_runner_cannot_run(tmp_path: Path) -> None:
    registry = Registry()

    @registry.job.tags("gpu")
    def x(ctx: Context) -> None: ...

    with pytest.raises(NoRunnerError):
        registry.run_jobs(Context(repo_path=tmp_path, commit=COMMIT), dispatcher=StandaloneDispatcher(["docker"]))


# -- job trees stay on one runner where possible


def test_the_first_runner_that_covers_a_tree_owns_all_of_it(coordinator: Coordinator) -> None:
    state = coordinator.state
    assert state.claim(COMMIT, "x", "runner-01", "x", True) == (True, "runner-01", True)
    assert state.claim(COMMIT, "y", "runner-02", "x", True) == (
        False,
        "runner-01",
        False,
    )  # could, but the tree is taken
    assert state.status(COMMIT, "y")["state"] == "unclaimed"  # the owner has not asked for y yet
    assert state.claim(COMMIT, "y", "runner-01", "x", True) == (True, "runner-01", True)
    assert state.claim(COMMIT, "y", "runner-02", "x", True) == (False, "runner-01", False)


def test_a_runner_that_does_not_cover_a_tree_splits_it(coordinator: Coordinator) -> None:
    state = coordinator.state
    assert state.claim(COMMIT, "x", "runner-01", "x", False) == (True, "runner-01", False)
    assert state.claim(COMMIT, "y", "runner-02", "x", True) == (True, "runner-02", False)  # split: per job from here
    assert state.claim(COMMIT, "z", "runner-01", "x", True) == (True, "runner-01", False)


def test_trees_are_independent_per_commit_and_name(coordinator: Coordinator) -> None:
    state = coordinator.state
    assert state.claim(COMMIT, "x", "runner-01", "x", True)[2]
    assert state.claim(COMMIT, "other", "runner-02", "other", True)[2]
    assert state.claim("another-commit", "x", "runner-02", "x", True)[2]


def test_claims_without_a_tree_are_per_job_as_before(coordinator: Coordinator) -> None:
    assert coordinator.state.claim(COMMIT, "x", "runner-01") == (True, "runner-01", False)
    assert coordinator.state.claim(COMMIT, "y", "runner-02") == (True, "runner-02", False)


def test_clients_learn_whether_they_own_a_tree(coordinator: Coordinator) -> None:
    first = coordinator.client("runner-01", ("a", "b"))
    second = coordinator.client("runner-02", ("a", "b"))
    assert first.claim("x", ("a",), "x", ("a", "b"))
    assert first.owns_tree("x")
    assert not second.claim("y", ("b",), "x", ("a", "b"))  # taken by the tree's owner
    assert not second.owns_tree("x")
    assert first.claim("y", ("b",), "x", ("a", "b"))


def test_a_client_missing_tags_of_the_tree_does_not_own_it(coordinator: Coordinator) -> None:
    only_a = coordinator.client("runner-01", ("a",))
    assert only_a.claim("x", ("a",), "x", ("a", "b"))
    assert not only_a.owns_tree("x")  # it took x alone: the tree is split


def test_a_claim_with_an_unusable_tree_name_is_refused(coordinator: Coordinator) -> None:
    body = json.dumps({"commit": COMMIT, "job": "x", "runner": "runner-01", "tree": ".."}).encode()
    assert raw(coordinator, "POST", "/claims", body)[0] == 400


REPO_KEY = "repo-key"


# -- finding a runner for a tree when the first claimer lacks tags


class FakeMembers:
    """Answers `ask` with `chosen`; with `gate`, the answer waits until the test lets it through."""

    def __init__(self, chosen: str | None = None, gate: bool = False) -> None:
        self.chosen = chosen
        self.asked: list[tuple[str, str, tuple[str, ...], str, str]] = []
        self.released: list[tuple[str, str]] = []
        self.entered = threading.Event()
        self.proceed = threading.Event()
        if not gate:
            self.proceed.set()

    def ask(self, commit: str, tree: str, tree_tags: tuple[str, ...], repo: str, requester: str) -> str | None:
        self.asked.append((commit, tree, tree_tags, repo, requester))
        self.entered.set()
        assert self.proceed.wait(30)
        return self.chosen

    def release(self, name: str, commit: str) -> None:
        self.released.append((name, commit))


def claim_in_thread(state: CoordinatorState, results: dict, key: str, *args, **kwargs) -> threading.Thread:
    thread = threading.Thread(target=lambda: results.__setitem__(key, state.claim(*args, **kwargs)))
    thread.start()
    return thread


def test_a_runner_that_lacks_tags_makes_the_coordinator_ask_the_others() -> None:
    members = FakeMembers("runner-02")
    state = CoordinatorState(members)
    answer = state.claim(COMMIT, "x", "runner-01", "x", False, ("a", "b"), "repo")
    assert answer == (False, "runner-02", False)  # the tree goes to the runner that accepted
    assert members.asked == [(COMMIT, "x", ("a", "b"), "repo", "runner-01")]
    assert state.status(COMMIT, "x")["state"] == "unclaimed"  # the new owner has to claim it
    assert state.claim(COMMIT, "x", "runner-02", "x", True, ("a", "b"), "repo") == (True, "runner-02", True)
    assert state.claim(COMMIT, "y", "runner-01", "x", False, ("a", "b"), "repo") == (False, "runner-02", False)
    assert len(members.asked) == 1  # decided once per tree


def test_the_tree_is_split_when_nobody_else_can_take_it() -> None:
    members = FakeMembers(None)
    state = CoordinatorState(members)
    assert state.claim(COMMIT, "x", "runner-01", "x", False, ("a", "b"), "repo") == (True, "runner-01", False)
    assert state.claim(COMMIT, "y", "runner-02", "x", False, ("a", "b"), "repo") == (True, "runner-02", False)
    assert len(members.asked) == 1


def test_a_runner_that_covers_the_tree_is_never_made_to_wait_or_asked_about() -> None:
    members = FakeMembers("runner-02")
    state = CoordinatorState(members)
    assert state.claim(COMMIT, "x", "runner-03", "x", True, ("a",), "repo") == (True, "runner-03", True)
    assert members.asked == []


def test_other_claims_of_the_tree_wait_for_the_search_and_follow_its_result() -> None:
    members = FakeMembers("runner-03", gate=True)
    state = CoordinatorState(members)
    results: dict[str, tuple] = {}
    first = claim_in_thread(state, results, "first", COMMIT, "x", "runner-01", "x", False, ("a", "b"), "repo")
    assert members.entered.wait(10)  # the search is on
    second = claim_in_thread(state, results, "second", COMMIT, "y", "runner-02", "x", False, ("a", "b"), "repo")
    members.proceed.set()
    first.join(10)
    second.join(10)
    assert results["first"] == (False, "runner-03", False)
    assert results["second"] == (False, "runner-03", False)  # it did not take y while the others were asked
    assert len(members.asked) == 1


def test_a_runner_that_covers_the_tree_takes_it_during_the_search_and_the_accepted_slot_is_released() -> None:
    members = FakeMembers("runner-02", gate=True)
    state = CoordinatorState(members)
    results: dict[str, tuple] = {}
    first = claim_in_thread(state, results, "first", COMMIT, "x", "runner-01", "x", False, ("a", "b"), "repo")
    assert members.entered.wait(10)
    assert state.claim(COMMIT, "y", "runner-03", "x", True, ("a", "b"), "repo") == (True, "runner-03", True)
    members.proceed.set()
    first.join(10)
    assert results["first"] == (False, "runner-03", False)  # the tree is runner-03's
    assert members.released == [("runner-02", COMMIT)]  # runner-02 gets its slot back


def test_a_claim_that_waits_too_long_for_the_search_just_proceeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pyci.runner.coordinator.COORDINATOR_NEGOTIATION_TIMEOUT", 0.05)
    members = FakeMembers("runner-03", gate=True)
    state = CoordinatorState(members)
    results: dict[str, tuple] = {}
    first = claim_in_thread(state, results, "first", COMMIT, "x", "runner-01", "x", False, ("a",), "repo")
    assert members.entered.wait(10)
    assert state.claim(COMMIT, "y", "runner-02", "x", False, ("a",), "repo") == (True, "runner-02", False)
    members.proceed.set()
    first.join(10)
    assert results["first"] == (False, "runner-03", False)  # the search still decides for the one that asked


# -- announcements over HTTP


def test_runners_announce_and_leave_over_http(coordinator: Coordinator) -> None:
    body = {"runner": "runner-01", "url": "http://one:9000", "tags": "a,b", "repo": REPO_KEY}
    assert raw(coordinator, "POST", "/runners", json.dumps(body).encode())[0] == 200
    [member] = coordinator.members.active()
    assert (member.name, member.url, member.tags, member.repo) == ("runner-01", "http://one:9000", {"a", "b"}, REPO_KEY)
    assert raw(coordinator, "POST", "/runners/runner-01/leave", b"{}")[0] == 200
    assert coordinator.members.active() == []


@pytest.mark.parametrize("url", ["file:///etc/passwd", "", "one:9000"])
def test_an_announcement_must_name_an_http_listener(coordinator: Coordinator, url: str) -> None:
    body = {"runner": "runner-01", "url": url, "tags": "", "repo": ""}
    assert raw(coordinator, "POST", "/runners", json.dumps(body).encode())[0] == 400
    assert coordinator.members.active() == []


def test_an_announcement_needs_a_usable_runner_name(coordinator: Coordinator) -> None:
    body = {"runner": "..", "url": "http://one:9000"}
    assert raw(coordinator, "POST", "/runners", json.dumps(body).encode())[0] == 400
    assert raw(coordinator, "POST", "/runners/../leave", b"{}")[0] in (400, 404)


def test_claims_over_http_carry_the_tree_tags_and_the_repository(coordinator: Coordinator) -> None:
    asked: list[tuple] = []

    class Spy:
        def ask(self, commit: str, tree: str, tree_tags: tuple[str, ...], repo: str, requester: str) -> None:
            asked.append((commit, tree, tree_tags, repo, requester))

        def release(self, name: str, commit: str) -> None: ...

    coordinator.state._members = Spy()
    client = coordinator.client("runner-01", ("a",))
    client.repo = REPO_KEY
    assert client.claim("x", ("a",), "x", ("a", "b"))
    assert asked == [(COMMIT, "x", ("a", "b"), REPO_KEY, "runner-01")]


def test_the_active_runners_can_be_listed(coordinator: Coordinator) -> None:
    status, body = raw(coordinator, "GET", "/runners")
    assert (status, json.loads(body)) == (200, {"runners": []})
    coordinator.members.announce("runner-02", "http://two:9000", frozenset({"b", "a"}), REPO_KEY)
    status, body = raw(coordinator, "GET", "/runners")
    assert json.loads(body)["runners"] == [
        {"runner": "runner-02", "url": "http://two:9000", "tags": ["a", "b"], "repo": REPO_KEY}
    ]
