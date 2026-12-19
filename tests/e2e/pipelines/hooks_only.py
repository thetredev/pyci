"""A pipeline without jobs: only its hooks run. Pushed as ci.py by tests/e2e/test_pipelines.py."""

import pyci
from pyci import Context, Hook, HookType


@pyci.on(HookType.JOB_STARTED)
def started(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("hooks_only started, status %s", getattr(hook.payload, "status", "not known yet"))


@pyci.on(HookType.JOB_FINISHED)
def finished(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("hooks_only finished: %s", hook.payload.status)
