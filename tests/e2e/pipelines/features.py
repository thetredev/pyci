"""A pipeline that uses what the fleet's own pipeline (tests/e2e/repo/ci.py) does not: hooks, `ctx.data`, files,
`pyci.command`, git workspaces and conditional needs. Pushed as ci.py by tests/e2e/test_pipelines.py.

Every job checks what it gets itself, so the run only succeeds if all of it works. `flaky` fails on purpose: `recover`
handles that (`failed(flaky)`), `celebrate` is skipped (`succeeded(flaky)`), and the run still succeeds.
"""

import pyci
from pyci import Context, Hook, HookType

# pipeline-wide: every job gets its own workspace, a shallow clone; submodules (there are none) only where asked for
pyci.git.strategy = pyci.git.FETCH
pyci.git.depth = 1
pyci.git.submodules.strategy = pyci.git.submodules.NONE
pyci.git.submodules.depth = 1


@pyci.on(HookType.JOB_STARTED)
def started(ctx: Context, hook: Hook) -> None:
    ctx.logger.info(
        "features started: git %s depth %s, submodules %s depth %s",
        pyci.git.strategy,
        pyci.git.depth,
        pyci.git.submodules.strategy,
        pyci.git.submodules.depth,
    )


@pyci.on(HookType.JOB_FINISHED)
def finished(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("features finished: %s", hook.payload.status)


@pyci.job.git.strategy(pyci.git.CLONE)
@pyci.job.git.depth(1)
def prepare(ctx: Context) -> None:
    pyci.command("git", "rev-parse --is-shallow-repository", cwd=ctx.repo_path)
    try:
        pyci.command("true", cwd="/")
    except ValueError:
        ctx.logger.info("pyci.command stays in the run directory")
    else:
        raise AssertionError("pyci.command ran outside the run directory")
    ctx.data = {"prepared": ctx.commit}
    with ctx.files.open("notes.txt") as notes:  # the default mode appends and reads
        notes.write("prepared\n")


@pyci.job.needs(prepare)
@pyci.job.git.strategy(pyci.git.FETCH)
@pyci.job.git.submodules.strategy(pyci.git.submodules.NORMAL)
def use(ctx: Context) -> None:
    assert ctx.data == {"prepared": ctx.commit}, f"use got {ctx.data!r} from prepare"
    assert (ctx.repo_path / "ci.py").is_file(), "a FETCH workspace has the commit checked out"
    with ctx.files.open("notes.txt", "r") as notes:
        assert notes.read() == "prepared\n"
    with ctx.files.open("notes.txt", "rb") as notes:
        assert notes.read() == b"prepared\n"
    try:
        ctx.files.path("../outside.txt")
    except ValueError:
        ctx.logger.info("the file store stays in its directory")
    else:
        raise AssertionError("a file outside the file store was accepted")


@pyci.job.git.strategy(pyci.git.EMPTY)
def empty(ctx: Context) -> None:
    assert not any(ctx.repo_path.iterdir()), "an EMPTY workspace is empty"


@pyci.job()
@pyci.job.git.strategy(pyci.git.NONE)
def untouched(ctx: Context) -> None:
    assert ctx.repo_path.is_dir()


@pyci.job.git.submodules.strategy(pyci.git.submodules.RECURSIVE)
@pyci.job.git.submodules.depth(1)
def submodules(ctx: Context) -> None:
    assert (ctx.repo_path / "ci.py").is_file()


@pyci.job.artifacts({"report.zip": ["report.txt"]})
def report(ctx: Context) -> None:
    # alone in its tree, so the runner that runs it keeps the file: nothing is uploaded
    with ctx.files.open("report.txt", "w") as file:
        file.write("report")


@pyci.job
def flaky(ctx: Context) -> None:
    raise RuntimeError("flaky fails on purpose")


@pyci.job
@pyci.needs(pyci.failed(flaky))
def recover(ctx: Context) -> None:
    ctx.logger.info("recover handled the failure of flaky")


@pyci.job.needs(pyci.succeeded(flaky))
def celebrate(ctx: Context) -> None:
    raise AssertionError("celebrate runs only if flaky succeeded")
