"""PyCI's own pipeline, written as user code on top of the PyCI framework."""

import subprocess

import pyci
from pyci import Context, Event, EventType


def uv_run(ctx: Context, *args: str) -> None:
    subprocess.run(["uv", "run", *args], cwd=ctx.repo_path, check=True)


@pyci.job
def lint(ctx: Context) -> None:
    uv_run(ctx, "ruff", "check", ".")
    uv_run(ctx, "ruff", "format", "--check", ".")
    uv_run(ctx, "ty", "check")


@pyci.job.needs(lint)
def test(ctx: Context) -> None:
    uv_run(ctx, "pytest", "-q")


@pyci.on(EventType.JOB_FINISHED)
def report(ctx: Context, event: Event) -> None:
    ctx.logger.info("PyCI pipeline %s at %s", event.payload["status"], ctx.commit)
