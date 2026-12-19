"""A pipeline whose run fails: pushed as ci.py by tests/e2e/test_pipelines.py.

`breaks` fails on the runner that owns its tree, so `after` never runs and the runners that wait for either of them
learn that from the coordinator. `broken_image` fails inside its container.
"""

import pyci
from pyci import Context, Hook, HookType


@pyci.on(HookType.JOB_FINISHED)
def finished(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("failing finished: %s", hook.payload.status)


@pyci.job.tags("docker-01")
def breaks(ctx: Context) -> None:
    raise RuntimeError("breaks fails on purpose")


@pyci.job.needs(breaks).tags("docker-02")
def after(ctx: Context) -> None:
    raise AssertionError("after must not run: breaks failed")


@pyci.job.image("python:3.15-alpine")
def broken_image(ctx: Context) -> None:
    raise RuntimeError("broken_image fails on purpose")
