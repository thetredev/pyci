"""PyCI's own pipeline, written as user code on top of the PyCI framework."""

import pyci
from pyci import Context, Hook, HookType


def uv(ctx: Context, *args: str) -> None:
    pyci.command("uv run", *args)


@pyci.job
def lint(ctx: Context) -> None:
    uv(ctx, "ruff", "check", ".")
    uv(ctx, "ruff", "format", "--check", ".")
    uv(ctx, "ty", "check")


@pyci.job.needs(lint)
def test(ctx: Context) -> None:
    uv(ctx, "pytest", "-q")


@pyci.on(HookType.JOB_FINISHED)
def report(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("PyCI pipeline %s at %s", hook.payload["status"], ctx.commit)
