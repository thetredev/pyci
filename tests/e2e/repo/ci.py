"""The pipeline of the E2E tests: two jobs that need different runners and hand a file over, and one that needs none.

Two more jobs declare an image, each its own, and share a volume: they run in containers that the runner spawns
with `docker run`, which the tests check.

`build` can only run on a runner with the tag `docker-01`, `test` only on one with `docker-02`. They form one job
tree, so whether the file travels as an artifact through the coordinator or stays local depends on which runners
the fleet finds for the tree: that is what the tests look at.
"""

import sys

import pyci
from pyci import Context

ARTIFACT = {"build.zip": ["build.txt"]}


@pyci.job.tags("docker-01").artifacts(ARTIFACT)
def build(ctx: Context) -> None:
    with ctx.files.open("build.txt", "w") as file:
        file.write(f"built {ctx.commit}")
    ctx.logger.info("build ran for %s", ctx.commit)


@pyci.job.needs(build).artifacts(ARTIFACT).tags("docker-02")
def test(ctx: Context) -> None:
    with ctx.files.open("build.txt") as file:
        content = file.read()
    if content != f"built {ctx.commit}":
        raise RuntimeError(f"test saw {content!r}, not the file build wrote")
    ctx.logger.info("test saw the file of build")


@pyci.job
def lint(ctx: Context) -> None:
    ctx.logger.info("lint ran for %s", ctx.commit)


def in_a_container() -> bool:
    """Jobs on the runner run in a venv under its builds directory; the python of the job images is the system's."""
    return sys.prefix == "/usr/local"


@pyci.job.image("python:3.15-slim")
def image_first(ctx: Context) -> None:
    assert in_a_container(), f"image_first runs in {sys.prefix}, not in a container"
    assert ctx.tree_dir is not None, "the runner has a volume, so a tree on one runner gets a tree directory"
    (ctx.tree_dir / "shared.txt").write_text(f"written by image_first for {ctx.commit}")
    with ctx.files.open("first.txt", "w") as file:
        file.write("files are shared, too")


@pyci.job.image("python:3.15-alpine").needs(image_first)
def image_second(ctx: Context) -> None:
    assert in_a_container(), f"image_second runs in {sys.prefix}, not in a container"
    assert ctx.tree_dir is not None
    # another image, another container: what image_first left on the volume and in the files is here
    assert (ctx.tree_dir / "shared.txt").read_text() == f"written by image_first for {ctx.commit}"
    with ctx.files.open("first.txt") as file:
        assert file.read() == "files are shared, too"
    ctx.logger.info("image_second saw the files of image_first")
