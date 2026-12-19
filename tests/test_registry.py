from pathlib import Path

import pytest

from pyci import Context, Event, EventType, Registry


@pytest.fixture
def context(tmp_path: Path) -> Context:
    return Context(repo_path=tmp_path, commit="abc123")


def test_handlers_run_in_registration_order(context: Context) -> None:
    registry = Registry()
    calls: list[str] = []

    @registry.on(EventType.TEST)
    def first(ctx: Context, event: Event) -> None:
        calls.append("first")

    @registry.on(EventType.TEST)
    def second(ctx: Context, event: Event) -> None:
        calls.append("second")

    assert registry.dispatch(context, Event(EventType.TEST)) == 2
    assert calls == ["first", "second"]


def test_dispatch_ignores_other_event_types(context: Context) -> None:
    registry = Registry()

    @registry.on(EventType.BUILD)
    def build(ctx: Context, event: Event) -> None:
        raise AssertionError("must not run")

    assert registry.dispatch(context, Event(EventType.PUBLISH)) == 0


def test_handler_receives_payload(context: Context) -> None:
    registry = Registry()
    seen: list[object] = []

    @registry.on(EventType.JOB_STARTED)
    def start(ctx: Context, event: Event) -> None:
        seen.append(event.payload["job"])

    registry.dispatch(context, Event(EventType.JOB_STARTED, {"job": "42"}))
    assert seen == ["42"]
