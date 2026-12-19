import logging
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from pyci import (
    Context,
    DependencyError,
    GitStrategy,
    Hook,
    HookType,
    Payload,
    Registry,
    SubmoduleStrategy,
    failed,
    succeeded,
)
from pyci.artifacts import ArtifactDownload, ArtifactUpload
from pyci.constants import LOGGER_FRAMEWORK, RUN_STATUS_SUCCESS
from pyci.registry import ArtifactPlan, JobFunction


@pytest.fixture
def context(tmp_path: Path) -> Context:
    return Context(repo_path=tmp_path, commit="abc123")


def test_handlers_run_in_registration_order(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []

    @registry.on(HookType.JOB_STARTED)
    def first(ctx: Context, hook: Hook) -> None:
        calls.append("first")

    @registry.on(HookType.JOB_STARTED)
    def second(ctx: Context, hook: Hook) -> None:
        calls.append("second")

    assert registry.dispatch(context, Hook(HookType.JOB_STARTED)) == 2
    assert calls == ["first", "second"]


def test_dispatch_ignores_other_hook_types(context: Context) -> None:
    registry = Registry()

    @registry.on(HookType.JOB_STARTED)
    def start(ctx: Context, hook: Hook) -> None:
        raise AssertionError("must not run")

    assert registry.dispatch(context, Hook(HookType.JOB_FINISHED)) == 0


def test_handler_receives_payload(context: Context) -> None:
    registry = Registry()
    seen: list[object] = []

    @registry.on(HookType.JOB_STARTED)
    def start(ctx: Context, hook: Hook) -> None:
        seen.append(hook.payload["job"])

    registry.dispatch(context, Hook(HookType.JOB_STARTED, Payload(job="42")))
    assert seen == ["42"]


def _job(registry: Registry, calls: list[str], name: str, needs: Sequence[Any] = ()) -> JobFunction:
    def function(ctx: Context) -> None:
        calls.append(name)

    function.__name__ = name
    return registry.job.needs(*needs)(function) if needs else registry.job(function)


def test_jobs_run_in_declaration_order_with_one_worker(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _job(registry, calls, "a")
    _job(registry, calls, "b")
    assert registry.run_jobs(context, max_workers=1) == 2
    assert calls == ["a", "b"]


def test_needs_by_name_runs_dependency_first(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _job(registry, calls, "unit", needs=["lint"])
    _job(registry, calls, "lint")
    registry.run_jobs(context)
    assert calls == ["lint", "unit"]


def test_needs_by_function(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    a = _job(registry, calls, "a")
    _job(registry, calls, "b", needs=[a])
    _job(registry, calls, "c")
    registry.run_jobs(context, max_workers=1)
    assert calls == ["a", "b", "c"]


def test_diamond_runs_shared_dependency_once(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _job(registry, calls, "deploy", needs=["unit", "lint"])
    _job(registry, calls, "unit", needs=["build"])
    _job(registry, calls, "lint", needs=["build"])
    _job(registry, calls, "build")
    registry.run_jobs(context)
    assert calls[0] == "build"  # unit and lint run in parallel, in either order
    assert sorted(calls[1:3]) == ["lint", "unit"]
    assert calls[3] == "deploy"


def test_failing_job_stops_the_rest(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []

    @registry.job()
    def boom(ctx: Context) -> None:
        raise RuntimeError

    _job(registry, calls, "after")
    with pytest.raises(RuntimeError):
        registry.run_jobs(context, max_workers=1)
    assert calls == []


def test_needs_unknown_raises() -> None:
    registry = Registry()
    _job(registry, [], "a", needs=["missing"])
    with pytest.raises(DependencyError, match="missing"):
        registry.jobs_in_order()


def test_needs_foreign_function_raises() -> None:
    registry = Registry()
    _job(registry, [], "a")
    foreign = _job(Registry(), [], "a")
    _job(registry, [], "b", needs=[foreign])
    with pytest.raises(DependencyError, match="'a'"):
        registry.jobs_in_order()


def test_needs_cycle_raises() -> None:
    registry = Registry()
    _job(registry, [], "a", needs=["b"])
    _job(registry, [], "b", needs=["a"])
    with pytest.raises(DependencyError, match="cycle"):
        registry.jobs_in_order()


def test_duplicate_job_name_raises() -> None:
    registry = Registry()
    _job(registry, [], "a")
    with pytest.raises(ValueError, match="already registered"):
        _job(registry, [], "a")


def test_bare_job_decorator(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []

    @registry.job
    def a(ctx: Context) -> None:
        calls.append("a")

    @registry.job.needs(a)
    def b(ctx: Context) -> None:
        calls.append("b")

    assert registry.run_jobs(context) == 2
    assert calls == ["a", "b"]


WAIT = 10  # generous upper bound so a regression fails instead of hanging


def test_independent_jobs_run_concurrently(context: Context) -> None:
    registry = Registry()
    barrier = threading.Barrier(2, timeout=WAIT)

    @registry.job
    def a(ctx: Context) -> None:
        barrier.wait()

    @registry.job
    def b(ctx: Context) -> None:
        barrier.wait()

    assert registry.run_jobs(context) == 2


def test_dependent_job_waits_for_slow_dependency(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    fast_done = threading.Event()

    @registry.job
    def slow(ctx: Context) -> None:
        assert fast_done.wait(WAIT)
        calls.append("slow")

    @registry.job
    def fast(ctx: Context) -> None:
        calls.append("fast")
        fast_done.set()

    @registry.job.needs(slow)
    def after(ctx: Context) -> None:
        calls.append("after")

    registry.run_jobs(context)
    assert calls == ["fast", "slow", "after"]


def test_max_workers_one_runs_serially(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _job(registry, calls, "a")
    _job(registry, calls, "b")
    _job(registry, calls, "c", needs=["a"])
    assert registry.run_jobs(context, max_workers=1) == 3
    assert calls == ["a", "b", "c"]


def test_failure_lets_running_jobs_finish_and_starts_no_dependents(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    failed = threading.Event()

    @registry.job
    def boom(ctx: Context) -> None:
        failed.set()
        raise RuntimeError("boom")

    @registry.job
    def sibling(ctx: Context) -> None:
        assert failed.wait(WAIT)
        calls.append("sibling")

    @registry.job.needs(boom)
    def dependent(ctx: Context) -> None:
        calls.append("dependent")

    with pytest.raises(RuntimeError, match="boom"):
        registry.run_jobs(context)
    assert calls == ["sibling"]


def test_job_start_and_finish_are_logged(context: Context, caplog: pytest.LogCaptureFixture) -> None:
    registry = Registry()

    @registry.job
    def good(ctx: Context) -> None:
        pass

    @registry.job
    def bad(ctx: Context) -> None:
        raise RuntimeError

    with caplog.at_level(logging.INFO, logger=LOGGER_FRAMEWORK), pytest.raises(RuntimeError):
        registry.run_jobs(context)
    messages = [record.getMessage() for record in caplog.records]
    assert "Job good started" in messages
    assert "Job bad started" in messages
    assert any(m.startswith("Job good finished: success after") for m in messages)
    assert any(m.startswith("Job bad finished: failed after") for m in messages)


def test_stacked_needs_below_job(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    a = _job(registry, calls, "a")
    b = _job(registry, calls, "b")

    @registry.job()
    @registry.needs(a, b)
    def c(ctx: Context) -> None:
        calls.append("c")

    assert registry.run_jobs(context, max_workers=1) == 3
    assert calls[-1] == "c"


def test_needs_above_job_and_repeated_needs_add_up(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    a = _job(registry, calls, "a")
    _job(registry, calls, "b")

    @registry.needs("a")
    @registry.needs("b")
    @registry.job
    def c(ctx: Context) -> None:
        calls.append("c")

    assert registry.jobs_in_order()[-1][0] == "c"
    assert registry._jobs["c"][1] == ("b", "a")
    registry.run_jobs(context)
    assert calls[-1] == "c"
    assert a in (fn for _, fn in registry.jobs_in_order())


def test_data_is_handed_from_job_to_dependent_job(context: Context) -> None:
    registry = Registry()
    seen: list[object] = []
    assert context.data is None

    @registry.job
    def generate(ctx: Context) -> None:
        ctx.data = {"bytes": 0x1246561}

    @registry.job.needs(generate)
    def consume(ctx: Context) -> None:
        seen.append(ctx.data)

    registry.run_jobs(context)
    assert seen == [{"bytes": 0x1246561}]


def test_job_without_git_settings_has_none() -> None:
    registry = Registry()
    _job(registry, [], "a")
    assert registry.git_settings_for("a") is None


def test_job_git_decorators_declare_the_job_and_stack_with_needs(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    dep = _job(registry, calls, "dep")

    @registry.job.git.strategy(registry.git.CLONE)
    @registry.job.git.depth(1)
    @registry.job.git.submodules.strategy(registry.git.submodules.RECURSIVE)
    @registry.job.git.submodules.depth(2)
    @registry.job.needs(dep)
    def x(ctx: Context) -> None:
        calls.append("x")

    settings = registry.git_settings_for("x")
    assert settings is not None
    assert (settings.strategy, settings.depth) == (GitStrategy.CLONE, 1)
    assert (settings.submodule_strategy, settings.submodule_depth) == (SubmoduleStrategy.RECURSIVE, 2)
    registry.run_jobs(context)
    assert calls == ["dep", "x"]


def test_git_decorator_above_plain_job_does_not_register_twice() -> None:
    registry = Registry()

    @registry.job.git.depth(3)
    @registry.job
    def x(ctx: Context) -> None:
        pass

    settings = registry.git_settings_for("x")
    assert settings is not None
    assert settings.depth == 3


def test_git_decorator_rejects_invalid_values_without_registering() -> None:
    registry = Registry()

    def x(ctx: Context) -> None:
        pass

    with pytest.raises(ValueError, match="git depth"):
        registry.job.git.depth(-1)(x)
    assert registry.jobs_in_order() == []


def test_pipeline_defaults_apply_to_every_job_and_jobs_override_them() -> None:
    registry = Registry()
    registry.git.strategy = registry.git.CLONE
    registry.git.depth = 5
    _job(registry, [], "plain")

    @registry.job.git.depth(1)
    def shallow(ctx: Context) -> None:
        pass

    plain = registry.git_settings_for("plain")
    shallow_settings = registry.git_settings_for("shallow")
    assert plain is not None
    assert shallow_settings is not None
    assert (plain.strategy, plain.depth) == (GitStrategy.CLONE, 5)
    assert (shallow_settings.strategy, shallow_settings.depth) == (GitStrategy.CLONE, 1)


def test_job_with_git_settings_runs_in_prepared_workspace_and_shares_data(context: Context, tmp_path: Path) -> None:
    registry = Registry()
    seen: dict[str, object] = {}
    prepared: list[tuple[str, GitStrategy]] = []

    @registry.job.git.strategy(registry.git.EMPTY)
    def isolated(ctx: Context) -> None:
        seen["isolated"] = ctx.repo_path
        ctx.data = "from isolated"

    @registry.job.needs(isolated)
    def shared(ctx: Context) -> None:
        seen["shared"] = ctx.repo_path
        seen["data"] = ctx.data

    def prepare(name: str, git: Any, ctx: Context) -> Path:
        prepared.append((name, git.strategy))
        return tmp_path / name

    registry.run_jobs(context, prepare=prepare)
    assert prepared == [("isolated", GitStrategy.EMPTY)]
    assert seen == {"isolated": tmp_path / "isolated", "shared": context.repo_path, "data": "from isolated"}


def test_git_settings_are_ignored_without_a_preparer(context: Context) -> None:
    registry = Registry()
    seen: list[Path] = []

    @registry.job.git.depth(1)
    def x(ctx: Context) -> None:
        seen.append(ctx.repo_path)

    registry.run_jobs(context)
    assert seen == [context.repo_path]


def test_failing_workspace_preparation_fails_the_job(context: Context) -> None:
    registry = Registry()

    @registry.job.git.depth(1)
    def x(ctx: Context) -> None:
        raise AssertionError("must not run")

    def prepare(name: str, git: Any, ctx: Context) -> Path:
        raise RuntimeError("clone failed")

    with pytest.raises(RuntimeError, match="clone failed"):
        registry.run_jobs(context, prepare=prepare)


def test_job_trees_group_jobs_connected_through_needs() -> None:
    registry = Registry()
    _job(registry, [], "a", needs=["b"])
    _job(registry, [], "c")
    _job(registry, [], "b")
    _job(registry, [], "d")
    _job(registry, [], "e", needs=["c"])
    assert registry.job_trees() == [["a", "b"], ["c", "e"], ["d"]]


def test_job_trees_join_through_shared_dependencies() -> None:
    registry = Registry()
    _job(registry, [], "x", needs=["base"])
    _job(registry, [], "y", needs=["base"])
    _job(registry, [], "base")
    _job(registry, [], "other")
    assert registry.job_trees() == [["x", "y", "base"], ["other"]]


def test_job_trees_of_nothing_is_empty() -> None:
    assert Registry().job_trees() == []


def test_run_jobs_only_runs_the_given_tree(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _job(registry, calls, "a")
    _job(registry, calls, "b", needs=["a"])
    _job(registry, calls, "c")
    assert registry.run_jobs(context, only=["a", "b"]) == 2
    assert calls == ["a", "b"]


def test_run_jobs_only_must_be_closed_under_needs(context: Context) -> None:
    registry = Registry()
    _job(registry, [], "a")
    _job(registry, [], "b", needs=["a"])
    with pytest.raises(DependencyError, match="also need"):
        registry.run_jobs(context, only=["b"])
    with pytest.raises(DependencyError, match="unknown jobs"):
        registry.run_jobs(context, only=["nope"])


def _failing(registry: Registry, calls: list[str], name: str, *needs: Any) -> JobFunction:
    def function(ctx: Context) -> None:
        calls.append(name)
        raise RuntimeError(name)

    function.__name__ = name
    return registry.job.needs(*needs)(function) if needs else registry.job(function)


def test_failed_need_skips_handler_when_dependency_succeeds(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    x = _job(registry, calls, "x")
    _job(registry, calls, "y", [failed(x)])
    assert registry.run_jobs(context, max_workers=1) == 1
    assert calls == ["x"]


def test_failed_need_runs_handler_and_expected_failure_does_not_fail_the_run(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _failing(registry, calls, "x")
    _job(registry, calls, "y", [failed("x")])
    assert registry.run_jobs(context, max_workers=1) == 1
    assert calls == ["x", "y"]


def test_failing_handler_does_not_fail_the_run(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    x = _job(registry, calls, "x")
    _failing(registry, calls, "y", failed(x))
    assert registry.run_jobs(context, max_workers=1) == 1
    assert calls == ["x"]


def test_failing_handler_of_failed_job_does_not_fail_the_run(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _failing(registry, calls, "x")
    _failing(registry, calls, "y", failed("x"))
    assert registry.run_jobs(context, max_workers=1) == 0
    assert calls == ["x", "y"]


def test_plain_need_alongside_failed_need_still_fails_the_run(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    x = _failing(registry, calls, "x")
    _job(registry, calls, "y", [failed(x)])
    _job(registry, calls, "z", [x])
    with pytest.raises(RuntimeError, match="x"):
        registry.run_jobs(context, max_workers=1)
    assert calls == ["x", "y"]


def test_plain_dependents_of_failed_job_do_not_run_but_handlers_do(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _failing(registry, calls, "x")
    _job(registry, calls, "after", ["x"])
    _job(registry, calls, "handler", [failed("x")])
    with pytest.raises(RuntimeError):
        registry.run_jobs(context, max_workers=1)
    assert calls == ["x", "handler"]


def test_handler_of_skipped_job_is_skipped(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _failing(registry, calls, "a")
    _job(registry, calls, "x", ["a"])
    _job(registry, calls, "y", [failed("x")])
    with pytest.raises(RuntimeError):
        registry.run_jobs(context, max_workers=1)
    assert calls == ["a"]


def test_handler_can_mix_success_and_failed_needs(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    a = _job(registry, calls, "a")
    _failing(registry, calls, "b")
    _job(registry, calls, "mixed", [succeeded(a), failed("b")])
    assert registry.run_jobs(context, max_workers=1) == 2
    assert sorted(calls) == ["a", "b", "mixed"]


def test_failed_need_validates_and_orders_like_needs() -> None:
    registry = Registry()
    _job(registry, [], "y", [failed("ghost")])
    with pytest.raises(DependencyError):
        registry.jobs_in_order()
    cyclic = Registry()
    _job(cyclic, [], "a", [failed("b")])
    _job(cyclic, [], "b", ["a"])
    with pytest.raises(DependencyError, match="cycle"):
        cyclic.jobs_in_order()


def test_failed_need_joins_jobs_into_one_tree() -> None:
    registry = Registry()
    x = _job(registry, [], "x")
    _job(registry, [], "y", [failed(x)])
    assert registry.job_trees() == [["x", "y"]]


def test_plain_need_fails_the_run_when_the_dependency_fails(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _failing(registry, calls, "a")
    _job(registry, calls, "b", ["a"])
    with pytest.raises(RuntimeError, match="a"):
        registry.run_jobs(context, max_workers=1)
    assert calls == ["a"]


def test_explicit_succeeded_need_tolerates_dependency_failure(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    a = _failing(registry, calls, "a")
    _job(registry, calls, "b", [succeeded(a)])
    _job(registry, calls, "other")
    assert registry.run_jobs(context, max_workers=1) == 1
    assert calls == ["a", "other"]


def test_explicit_succeeded_need_runs_when_dependency_succeeds(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _job(registry, calls, "a")
    _job(registry, calls, "b", [succeeded("a")])
    assert registry.run_jobs(context, max_workers=1) == 2
    assert calls == ["a", "b"]


def test_succeeded_listener_failure_fails_the_run(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _job(registry, calls, "a")
    _failing(registry, calls, "b", succeeded("a"))
    with pytest.raises(RuntimeError, match="b"):
        registry.run_jobs(context, max_workers=1)


def test_plain_and_succeeded_needs_together_still_fail_the_run(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    a = _failing(registry, calls, "a")
    _job(registry, calls, "b", [a])
    _job(registry, calls, "c", [succeeded(a)])
    with pytest.raises(RuntimeError, match="a"):
        registry.run_jobs(context, max_workers=1)
    assert calls == ["a"]


def test_failed_and_succeeded_needs_together_handle_both_outcomes(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    a = _failing(registry, calls, "a")
    _job(registry, calls, "b", [failed(a)])
    _job(registry, calls, "c", [succeeded(a)])
    assert registry.run_jobs(context, max_workers=1) == 1
    assert calls == ["a", "b"]


def test_payload_attribute_and_item_access() -> None:
    hook = Hook(HookType.JOB_FINISHED, Payload(status=RUN_STATUS_SUCCESS))

    assert hook.payload.status == RUN_STATUS_SUCCESS
    assert hook.payload["status"] == RUN_STATUS_SUCCESS
    assert hook.payload == {"status": RUN_STATUS_SUCCESS}


def test_payload_missing_key() -> None:
    payload = Payload(a=1)

    with pytest.raises(AttributeError, match="no key 'b'"):
        _ = payload.b
    with pytest.raises(KeyError):
        _ = payload["b"]


def test_hook_default_payload_is_empty_payload() -> None:
    assert Hook(HookType.JOB_STARTED).payload == {}
    assert isinstance(Hook(HookType.JOB_STARTED).payload, Payload)


def test_tags_and_image_stack_with_other_decorators() -> None:
    registry = Registry()

    @registry.job.image("alpine:3.25")
    @registry.job.tags("docker")
    @registry.job.tags("gpu", "docker")
    def x(ctx: Context) -> None: ...

    assert registry.job_tags("x") == ("gpu", "docker")  # decorators apply bottom-up
    assert registry.job_image("x") == "alpine:3.25"
    assert registry.job_tags("other") == ()
    assert registry.job_image("other") is None
    assert [name for name, _ in registry.jobs_in_order()] == ["x"]


def test_decorators_chain() -> None:
    registry = Registry()

    @registry.job.tags("docker-01").image("alpine").artifacts({"abc.zip": ["abc.txt"]})
    def x(ctx: Context) -> None: ...

    @registry.job.needs(x).artifacts({"abc.zip": ["abc.txt"]}).tags("docker-02")
    def y(ctx: Context) -> None: ...

    assert registry.job_tags("x") == ("docker-01",)
    assert registry.job_image("x") == "alpine"
    assert registry.job_tags("y") == ("docker-02",)
    assert registry.artifact_plan("x").uploads == (ArtifactUpload("abc.zip", ("abc.txt",)),)
    assert registry.artifact_plan("y").downloads == (ArtifactDownload("x", "abc.zip", ("abc.txt",)),)
    assert registry.artifact_plan("y").uploads == ()
    assert registry.artifact_plan("nothing") == ArtifactPlan()


def test_needs_artifacts_then_artifacts_publishes() -> None:
    registry = Registry()

    @registry.job.artifacts({"a.zip": ["a.txt"]})
    def x(ctx: Context) -> None: ...

    @registry.job.needs(x).artifacts({"a.zip": ["a.txt"]}).artifacts({"b.zip": ["b.txt"]})
    def y(ctx: Context) -> None: ...

    assert registry.artifact_plan("y").uploads == (ArtifactUpload("b.zip", ("b.txt",)),)
    assert registry.artifact_plan("y").downloads == (ArtifactDownload("x", "a.zip", ("a.txt",)),)


def test_a_download_comes_from_the_one_needed_job_that_publishes_it() -> None:
    registry = Registry()

    @registry.job.artifacts({"a.zip": ["a.txt"]})
    def a(ctx: Context) -> None: ...

    @registry.job.artifacts({"b.zip": ["b.txt"]})
    def b(ctx: Context) -> None: ...

    @registry.job.needs(a, "b", succeeded(a)).artifacts({"a.zip": ["a.txt"], "b.zip": ["b.txt"]})
    def c(ctx: Context) -> None: ...

    assert [(d.job, d.name) for d in registry.artifact_plan("c").downloads] == [("a", "a.zip"), ("b", "b.zip")]


@pytest.mark.parametrize("sources", [("a",), ("a", "b")])
def test_a_download_nobody_or_several_publish_is_an_error(sources: tuple[str, ...]) -> None:
    registry = Registry()

    @registry.job.artifacts({"z.zip": ["a.txt"]} if len(sources) == 2 else {"other.zip": ["a.txt"]})
    def a(ctx: Context) -> None: ...

    @registry.job.artifacts({"z.zip": ["a.txt"]})
    def b(ctx: Context) -> None: ...

    @registry.job.needs(*sources).artifacts({"z.zip": ["a.txt"]})
    def c(ctx: Context) -> None: ...

    with pytest.raises(DependencyError, match=r"takes artifact 'z\.zip', but (none of|\[)"):
        registry.artifact_plan("c")


def test_a_download_from_a_job_run_only_after_failure_is_an_error() -> None:
    registry = Registry()

    @registry.job.artifacts({"a.zip": ["a.txt"]})
    def a(ctx: Context) -> None: ...

    @registry.job.needs(failed(a)).artifacts({"a.zip": ["a.txt"]})
    def c(ctx: Context) -> None: ...

    with pytest.raises(DependencyError, match="after a failure"):
        registry.artifact_plan("c")


@pytest.mark.parametrize(
    ("declare", "message"),
    [
        (lambda registry: registry.job.tags(""), "tag must be"),
        (lambda registry: registry.job.tags(" docker"), "tag must be"),
        (lambda registry: registry.job.tags(3), "tag must be"),
        (lambda registry: registry.job.image(""), "image must be"),
        (lambda registry: registry.job.artifacts({"dir/a.zip": ["a"]}), "plain file name"),
        (lambda registry: registry.job.artifacts({".a.zip": ["a"]}), "plain file name"),
        (lambda registry: registry.job.artifacts({"a.zip": []}), "list of file names"),
        (lambda registry: registry.job.artifacts({"a.zip": "a.txt"}), "list of file names"),
        (lambda registry: registry.job.artifacts({"a.zip": [""]}), "list of file names"),
    ],
)
def test_invalid_declarations_are_rejected(declare: Callable[[Registry], object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        declare(Registry())


def test_a_job_cannot_have_two_images() -> None:
    registry = Registry()

    def x(ctx: Context) -> None: ...

    registry.job.image("alpine")(x)
    registry.job.image("alpine")(x)  # the same image again is fine
    with pytest.raises(ValueError, match="already has the image 'alpine'"):
        registry.job.image("debian")(x)


def test_a_job_with_an_image_is_run_by_the_container_runner(tmp_path: Path) -> None:
    registry = Registry()
    ran: list[str] = []

    @registry.job.image("alpine")
    def x(ctx: Context) -> None:
        ran.append("called here")

    @registry.job.needs(x)
    def y(ctx: Context) -> None:
        ran.append("y")

    seen: list[tuple[str, str]] = []
    context = Context(repo_path=tmp_path, commit="abc")
    assert registry.run_jobs(context, containers=lambda ctx, name, image, tree, local: seen.append((name, image))) == 2
    assert seen == [("x", "alpine")]
    assert ran == ["y"]  # x's function was not called in this process


def test_a_job_with_an_image_fails_without_a_container_runner(tmp_path: Path) -> None:
    registry = Registry()

    @registry.job.image("alpine")
    def x(ctx: Context) -> None: ...

    with pytest.raises(RuntimeError, match="asks for the image 'alpine'"):
        registry.run_jobs(Context(repo_path=tmp_path, commit="abc"))


def test_call_job_calls_one_function_and_rejects_unknown_names(tmp_path: Path) -> None:
    registry = Registry()
    called: list[str] = []

    @registry.job
    def x(ctx: Context) -> None:
        called.append("x")

    registry.call_job("x", Context(repo_path=tmp_path, commit="abc"))
    assert called == ["x"]
    with pytest.raises(DependencyError, match="unknown job"):
        registry.call_job("nope", Context(repo_path=tmp_path, commit="abc"))
