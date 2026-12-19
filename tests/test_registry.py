import logging
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from pyci import Context, DependencyError, Event, EventType, Registry
from pyci.registry import JobFunction


@pytest.fixture
def context(tmp_path: Path) -> Context:
    return Context(repo_path=tmp_path, commit="abc123")


def test_handlers_run_in_registration_order(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []

    @registry.on(EventType.JOB_STARTED)
    def first(ctx: Context, event: Event) -> None:
        calls.append("first")

    @registry.on(EventType.JOB_STARTED)
    def second(ctx: Context, event: Event) -> None:
        calls.append("second")

    assert registry.dispatch(context, Event(EventType.JOB_STARTED)) == 2
    assert calls == ["first", "second"]


def test_dispatch_ignores_other_event_types(context: Context) -> None:
    registry = Registry()

    @registry.on(EventType.JOB_STARTED)
    def start(ctx: Context, event: Event) -> None:
        raise AssertionError("must not run")

    assert registry.dispatch(context, Event(EventType.JOB_FINISHED)) == 0


def test_handler_receives_payload(context: Context) -> None:
    registry = Registry()
    seen: list[object] = []

    @registry.on(EventType.JOB_STARTED)
    def start(ctx: Context, event: Event) -> None:
        seen.append(event.payload["job"])

    registry.dispatch(context, Event(EventType.JOB_STARTED, {"job": "42"}))
    assert seen == ["42"]


def _job(registry: Registry, calls: list[str], name: str, needs: Sequence[Any] = ()) -> JobFunction:
    def function(ctx: Context) -> None:
        calls.append(name)

    function.__name__ = name
    return registry.job.needs(*needs)(function) if needs else registry.job(function)


def test_jobs_run_in_declaration_order(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []
    _job(registry, calls, "a")
    _job(registry, calls, "b")
    assert registry.run_jobs(context) == 2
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
    assert calls == ["build", "unit", "lint", "deploy"]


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

    with caplog.at_level(logging.INFO, logger="pyci"), pytest.raises(RuntimeError):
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
