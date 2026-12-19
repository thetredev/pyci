"""PyCI's own pipeline, written as user code on top of the PyCI framework."""

import pyci
from pyci import Context, Hook, HookType


def uv(*args: str) -> None:
    pyci.command("uv run", *args)


@pyci.job
def lint(_: Context) -> None:
    uv("ruff check .")
    uv("ruff format --check .")
    uv("ty check")


@pyci.job.needs(lint)
def test(_: Context) -> None:
    uv("pytest -q")


@pyci.on(HookType.JOB_FINISHED)
def report(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("PyCI pipeline %s at %s", hook.payload["status"], ctx.commit)
