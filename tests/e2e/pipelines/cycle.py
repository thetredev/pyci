"""A pipeline that cannot run: its jobs need each other. Pushed as ci.py by tests/e2e/test_pipelines.py."""

import pyci
from pyci import Context, Hook, HookType


@pyci.on(HookType.JOB_FINISHED)
def finished(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("cycle finished: %s", hook.payload.status)


@pyci.job.needs("second")
def first(ctx: Context) -> None:
    raise AssertionError("first must not run")


@pyci.job.needs(first)
def second(ctx: Context) -> None:
    raise AssertionError("second must not run")
