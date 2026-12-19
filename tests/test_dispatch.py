import logging
from pathlib import Path

import pytest

from pyci import Context, DependencyError, NeedState, Registry
from pyci.dispatch import NoRunnerError, RemoteJobError, StandaloneDispatcher
from pyci.files import FileStore


@pytest.fixture
def context(tmp_path: Path) -> Context:
    return Context(repo_path=tmp_path, commit="abc", file_store=FileStore(tmp_path / "files" / "tree-x"))


class FakeDispatcher:
    """Claims what is not in `remote`; `outcomes` says how remote jobs ended."""

    def __init__(self, remote: dict[str, NeedState | None] | None = None) -> None:
        self.remote = remote or {}
        self.claims: list[tuple[str, tuple[str, ...]]] = []
        self.trees: list[tuple[str, tuple[str, ...]]] = []  # (tree, tree tags) of every claim
        self.local_trees: set[str] = set()  # trees this runner owns as a whole
        self.reports: list[tuple[str, NeedState, str]] = []
        self.fail_reports = False

    def claim(self, job: str, tags: tuple[str, ...], tree: str = "", tree_tags: tuple[str, ...] = ()) -> bool:
        self.claims.append((job, tags))
        self.trees.append((tree, tree_tags))
        return job not in self.remote

    def owns_tree(self, tree: str) -> bool:
        return tree in self.local_trees

    def wait(self, job: str) -> NeedState | None:
        return self.remote[job]

    def report(self, job: str, state: NeedState, tree: str) -> None:
        if self.fail_reports:
            raise OSError("coordinator is down")
        self.reports.append((job, state, tree))


def test_claimed_jobs_run_and_are_reported_with_their_tree(context: Context) -> None:
    registry = Registry()
    ran: list[str] = []

    @registry.job.tags("docker")
    def x(ctx: Context) -> None:
        ran.append("x")

    @registry.job.needs(x)
    def y(ctx: Context) -> None:
        ran.append("y")

    dispatcher = FakeDispatcher()
    assert registry.run_jobs(context, dispatcher=dispatcher) == 2
    assert ran == ["x", "y"]
    assert dispatcher.claims == [("x", ("docker",)), ("y", ())]
    assert dispatcher.reports == [("x", NeedState.SUCCESS, "tree-x"), ("y", NeedState.SUCCESS, "tree-x")]


def test_a_failing_job_is_reported_failed(context: Context) -> None:
    registry = Registry()

    @registry.job
    def x(ctx: Context) -> None:
        raise RuntimeError("boom")

    dispatcher = FakeDispatcher()
    with pytest.raises(RuntimeError, match="boom"):
        registry.run_jobs(context, dispatcher=dispatcher)
    assert dispatcher.reports == [("x", NeedState.FAILED, "tree-x")]


def test_a_job_without_a_file_store_reports_an_empty_tree(tmp_path: Path) -> None:
    registry = Registry()
    registry.job(lambda ctx: None)  # type: ignore[arg-type] - a nameless lambda is still a job
    dispatcher = FakeDispatcher()
    registry.run_jobs(Context(repo_path=tmp_path, commit="abc"), dispatcher=dispatcher)
    assert dispatcher.reports == [("<lambda>", NeedState.SUCCESS, "")]


def test_a_job_owned_by_another_runner_is_awaited_not_run(context: Context, caplog: pytest.LogCaptureFixture) -> None:
    registry = Registry()
    ran: list[str] = []

    @registry.job
    def x(ctx: Context) -> None:
        ran.append("x")

    @registry.job.needs(x)
    def y(ctx: Context) -> None:
        ran.append("y")

    dispatcher = FakeDispatcher({"x": NeedState.SUCCESS})
    with caplog.at_level(logging.INFO, logger="pyci"):
        assert registry.run_jobs(context, dispatcher=dispatcher) == 2
    assert ran == ["y"]
    assert "Job x runs on another runner" in caplog.text
    assert "Job x finished elsewhere: success" in caplog.text
    assert [report[0] for report in dispatcher.reports] == ["y"]


def test_a_remote_failure_fails_this_run_and_stops_the_rest(context: Context) -> None:
    registry = Registry()
    ran: list[str] = []

    @registry.job
    def x(ctx: Context) -> None: ...

    @registry.job.needs(x)
    def y(ctx: Context) -> None:
        ran.append("y")

    with pytest.raises(RemoteJobError, match="'x' failed on another runner"):
        registry.run_jobs(context, dispatcher=FakeDispatcher({"x": NeedState.FAILED}))
    assert ran == []


def test_a_remote_job_that_never_ran_skips_what_needs_it(context: Context) -> None:
    registry = Registry()
    ran: list[str] = []

    @registry.job
    def x(ctx: Context) -> None: ...

    @registry.job.needs(x)
    def y(ctx: Context) -> None:
        ran.append("y")

    assert registry.run_jobs(context, dispatcher=FakeDispatcher({"x": None})) == 0
    assert ran == []


def test_a_remote_failure_can_be_handled_with_failed(context: Context) -> None:
    from pyci import failed

    registry = Registry()
    ran: list[str] = []

    @registry.job
    def x(ctx: Context) -> None: ...

    @registry.job.needs(failed(x))
    def rollback(ctx: Context) -> None:
        ran.append("rollback")

    assert registry.run_jobs(context, dispatcher=FakeDispatcher({"x": NeedState.FAILED})) == 1
    assert ran == ["rollback"]


def test_a_report_that_cannot_be_sent_does_not_fail_the_job(context: Context, caplog: pytest.LogCaptureFixture) -> None:
    registry = Registry()

    @registry.job
    def x(ctx: Context) -> None: ...

    dispatcher = FakeDispatcher()
    dispatcher.fail_reports = True
    with caplog.at_level(logging.ERROR, logger="pyci"):
        assert registry.run_jobs(context, dispatcher=dispatcher) == 1
    assert "Could not report job x" in caplog.text


def test_standalone_dispatcher_takes_jobs_whose_tags_it_has(context: Context) -> None:
    registry = Registry()
    ran: list[str] = []

    @registry.job.tags("docker")
    def x(ctx: Context) -> None:
        ran.append("x")

    @registry.job
    def y(ctx: Context) -> None:
        ran.append("y")

    assert registry.run_jobs(context, dispatcher=StandaloneDispatcher(["docker", "gpu"])) == 2
    assert sorted(ran) == ["x", "y"]


def test_standalone_dispatcher_fails_a_job_nobody_can_run(context: Context) -> None:
    registry = Registry()

    @registry.job.tags("docker", "gpu")
    def x(ctx: Context) -> None: ...

    with pytest.raises(NoRunnerError, match=r"needs the tags \['docker', 'gpu'\], this runner has \['docker'\]"):
        registry.run_jobs(context, dispatcher=StandaloneDispatcher(["docker"]))


def test_standalone_dispatcher_has_no_other_runner_to_wait_for() -> None:
    dispatcher = StandaloneDispatcher([])
    with pytest.raises(RuntimeError, match="there is none"):
        dispatcher.wait("x")
    dispatcher.report("x", NeedState.SUCCESS, "tree-x")  # nobody to tell


class MemoryTransport:
    def __init__(self) -> None:
        self.stored: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple[str, str]] = []

    def upload(self, job: str, tree: str, name: str, source: Path) -> None:
        self.calls.append(("upload", job))
        self.stored[(job, name)] = source.read_bytes()

    def download(self, job: str, name: str, destination: Path) -> None:
        self.calls.append(("download", job))
        destination.write_bytes(self.stored[(job, name)])


def test_artifacts_are_published_after_a_job_and_taken_before_the_next(context: Context) -> None:
    registry = Registry()
    seen: list[str] = []

    @registry.job.artifacts({"abc.zip": ["abc.txt"]})
    def x(ctx: Context) -> None:
        with ctx.files.open("abc.txt", "w") as handle:
            handle.write("test")

    @registry.job.needs(x).artifacts({"abc.zip": ["abc.txt"]})
    def y(ctx: Context) -> None:
        seen.append(ctx.files.path("abc.txt").read_text())

    transport = MemoryTransport()
    assert registry.run_jobs(context, artifacts=transport) == 2
    assert transport.calls == [("upload", "x"), ("download", "x")]
    assert seen == ["test"]


def test_a_failing_job_publishes_nothing(context: Context) -> None:
    registry = Registry()

    @registry.job.artifacts({"abc.zip": ["abc.txt"]})
    def x(ctx: Context) -> None:
        with ctx.files.open("abc.txt", "w") as handle:
            handle.write("test")
        raise RuntimeError("boom")

    transport = MemoryTransport()
    with pytest.raises(RuntimeError, match="boom"):
        registry.run_jobs(context, artifacts=transport)
    assert transport.stored == {}


def test_declaring_artifacts_without_a_transport_is_an_error(context: Context) -> None:
    registry = Registry()

    @registry.job.artifacts({"abc.zip": ["abc.txt"]})
    def x(ctx: Context) -> None: ...

    with pytest.raises(DependencyError, match=r"declare artifacts, but there is no coordinator"):
        registry.run_jobs(context)


# -- job trees on one runner


class RecordingTransport:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def upload(self, job: str, tree: str, name: str, source: Path) -> None:
        self.calls.append(f"upload {job} {name}")

    def download(self, job: str, name: str, destination: Path) -> None:
        self.calls.append(f"download {job} {name}")
        raise FileNotFoundError(name)


def artifact_pipeline() -> tuple[Registry, list[str]]:
    registry = Registry()
    seen: list[str] = []

    @registry.job.tags("a", "b").artifacts({"abc.zip": ["abc.txt"]})
    def x(ctx: Context) -> None:
        with ctx.files.open("abc.txt", "w") as f:
            f.write("test")

    @registry.job.needs(x).artifacts({"abc.zip": ["abc.txt"]})
    def y(ctx: Context) -> None:
        with ctx.files.open("abc.txt") as f:
            seen.append(f.read())

    return registry, seen


def test_claims_name_the_tree_and_the_tags_of_all_its_jobs(context: Context) -> None:
    registry, _ = artifact_pipeline()
    dispatcher = FakeDispatcher()
    dispatcher.local_trees.add("x")
    registry.run_jobs(context, dispatcher=dispatcher, artifacts=RecordingTransport())
    assert dispatcher.trees == [("x", ("a", "b")), ("x", ("a", "b"))]


def test_a_tree_that_runs_here_as_a_whole_skips_artifact_transfers(context: Context) -> None:
    registry, seen = artifact_pipeline()
    dispatcher = FakeDispatcher()
    dispatcher.local_trees.add("x")
    transport = RecordingTransport()
    registry.run_jobs(context, dispatcher=dispatcher, artifacts=transport)
    assert transport.calls == []
    assert seen == ["test"]  # y read what x wrote: the tree shares its file store


def test_a_split_tree_still_moves_artifacts(context: Context) -> None:
    registry, _ = artifact_pipeline()
    transport = RecordingTransport()
    with pytest.raises(FileNotFoundError):  # the recording transport has nothing to download
        registry.run_jobs(context, dispatcher=FakeDispatcher(), artifacts=transport)
    assert transport.calls == ["upload x abc.zip", "download x abc.zip"]  # y takes x's zip


def test_a_lone_runner_needs_no_transport_for_artifacts(context: Context) -> None:
    registry, seen = artifact_pipeline()
    assert registry.run_jobs(context, dispatcher=StandaloneDispatcher(["a", "b"])) == 2
    assert seen == ["test"]


def test_a_split_tree_without_a_transport_fails_clearly(context: Context) -> None:
    registry, _ = artifact_pipeline()
    with pytest.raises(RuntimeError, match="declares artifacts, but there is no coordinator"):
        registry.run_jobs(context, dispatcher=FakeDispatcher())


def test_artifacts_without_any_dispatcher_or_transport_are_still_refused(context: Context) -> None:
    registry, _ = artifact_pipeline()
    with pytest.raises(DependencyError, match="no coordinator"):
        registry.run_jobs(context)
