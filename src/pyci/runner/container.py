"""Run one job in a container that the pipeline spawns with the `docker` or `podman` program.

The pipeline itself runs where the runner runs. Only a job that declares an image (`@pyci.job.image(...)`) is run
in a container, by `<program> run --rm ...`. PyCI assumes the program is installed and, for docker, that its daemon
socket is reachable; it does not check. The container runs this worker's `--container-job` mode on the same run
directory (mounted at the same path, so every path in a `Context` means the same inside), with the runner's own
`pyci` mounted read-only. Output goes to the job log like that of any other process of the run.

Every job gets its own container, whatever its job tree. What the jobs of one tree can share is the runner's
`volumes` (`volumes = [...]` in `config.toml`, any `docker run --volume` spec): if one runner runs every job of the
tree, each container mounts them and finds the tree's directory there, `<target>/<runner>/<commit>/tree-<first
job>` (`ctx.tree_dir`), created by whichever job comes first. A spec without a source (`/builds`) is anonymous:
PyCI makes one named volume per tree for it and removes it when the tree is done. A spec with a source
(`my_nfs_volume:/builds`, `/host/dir:/builds`) is persistent and mounted as given, never removed.
"""

import logging
import os
import re
import subprocess
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pyci
from pyci import Context
from pyci.constants import (
    COMMAND_RUN_DIR_ENV,
    CONTAINER_PYCI_MOUNT,
    CONTAINER_PYTHON,
    CONTAINER_ROOT_USER,
    CONTAINER_USERNS_PODMAN,
    CONTAINER_VOLUME_PREFIX,
    ENV_PYTHONPATH,
    ENV_TREE_DIR,
    EXECUTOR_PODMAN,
    LOGGER_FRAMEWORK,
    RUN_TREE_PREFIX,
    WORKER_FLAG_CONTAINER_JOB,
    WORKER_FLAG_FILES,
    WORKER_FLAG_JOB_REPO,
    WORKER_MODULE,
)


class ContainerError(Exception):
    """The container of a job could not be run or ended with a failure."""


@dataclass(frozen=True, slots=True)
class Volume:
    """One `volumes` entry: `target`, `source:target` or `source:target:options`."""

    source: str | None
    target: str
    options: str | None = None

    @property
    def anonymous(self) -> bool:
        """No source: nothing to keep, the volume only lives as long as its job tree."""
        return self.source is None


def parse_volume(spec: str) -> Volume:
    parts = spec.split(":")
    if len(parts) > 3 or not all(parts):
        raise ValueError(f"a volume is 'target', 'source:target' or 'source:target:options', got {spec!r}")
    if len(parts) == 1:
        source, target, options = None, parts[0], None
    else:
        source, target, options = parts[0], parts[1], (parts[2] if len(parts) == 3 else None)
    if not target.startswith("/"):
        raise ValueError(f"the path of a volume inside the container must be absolute, got {spec!r}")
    return Volume(source, target, options)


def _volume_name(runner: str, commit: str, tree: str, index: int) -> str:
    """The name of the volume that stands for an anonymous spec: one per job tree of a run."""
    raw = f"{CONTAINER_VOLUME_PREFIX}-{runner}-{commit}-{tree}-{index}"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", raw)


def container_command(
    program: str,
    image: str,
    name: str,
    context: Context,
    repo_path: Path,
    commit: str,
    run_dir: Path,
    volumes: Sequence[str] = (),
    tree_dir: str | None = None,
    pyci_dir: Path | None = None,
    options: Sequence[str] = (),
) -> list[str]:
    """The `<program> run` command line of job `name`; `repo_path` is the checkout that ci.py is loaded from.

    `volumes` are ready `--volume` arguments; `tree_dir` is the job tree's directory inside them, if shared.
    `pyci_dir` is the `pyci` package as the engine sees it (default: this process's own, which is only right when
    the engine runs on the same file system) and `options` go right after `run --rm`.
    """
    run_dir = run_dir.resolve()
    job_repo = context.repo_path.resolve()
    mounts = [run_dir]
    for path in (repo_path.resolve(), job_repo):
        if not any(path.is_relative_to(mount) for mount in mounts):
            mounts.append(path)
    command = [program, "run", "--rm", *options]
    if program == EXECUTOR_PODMAN:
        command.append(CONTAINER_USERNS_PODMAN)
    else:
        command += ["--user", f"{os.getuid()}:{os.getgid()}"]
    for mount in mounts:
        command += ["--volume", f"{mount}:{mount}"]
    command += ["--volume", f"{pyci_dir or Path(pyci.__file__).resolve().parent}:{CONTAINER_PYCI_MOUNT}/pyci:ro"]
    for volume in volumes:
        command += ["--volume", volume]
    command += ["--workdir", str(job_repo)]
    environment = {ENV_PYTHONPATH: CONTAINER_PYCI_MOUNT, COMMAND_RUN_DIR_ENV: str(run_dir), "PYTHONUNBUFFERED": "1"}
    if tree_dir is not None:
        environment[ENV_TREE_DIR] = tree_dir
    for key, value in environment.items():
        command += ["--env", f"{key}={value}"]
    command += [
        image,
        CONTAINER_PYTHON,
        "-m",
        WORKER_MODULE,
        WORKER_FLAG_CONTAINER_JOB,
        name,
        WORKER_FLAG_JOB_REPO,
        str(job_repo),
        WORKER_FLAG_FILES,
        str(context.files.root.resolve()),
        str(repo_path.resolve()),
        commit,
        str(run_dir),
    ]
    return command


class ContainerJobs:
    """Runs the jobs of one runner's job tree that declare an image, each in its own container."""

    def __init__(
        self,
        program: str,
        runner: str,
        repo_path: Path,
        commit: str,
        run_dir: Path,
        volumes: Iterable[str] = (),
        pyci_dir: Path | None = None,
        options: Sequence[str] = (),
    ) -> None:
        self._pyci_dir = pyci_dir
        self._options = list(options)
        self._program = program
        self._runner = runner
        self._repo_path = repo_path
        self._commit = commit
        self._run_dir = run_dir
        self._volumes = [parse_volume(spec) for spec in volumes]
        self._lock = threading.Lock()
        self._made: set[str] = set()  # anonymous volumes this tree created, removed again by `cleanup`

    def _mounts(self, tree: str, local: bool, image: str) -> tuple[list[str], str | None]:
        """The `--volume` arguments for a job of `tree`, and the tree's directory inside them (None: not shared).

        Anonymous volumes only make sense when the whole tree runs here: a tree split over runners cannot share them.
        """
        mounts: list[str] = []
        tree_dir: str | None = None
        for index, volume in enumerate(self._volumes):
            if volume.source is not None:
                mount = ":".join(part for part in (volume.source, volume.target, volume.options) if part)
            elif local:
                name = _volume_name(self._runner, self._commit, tree, index)
                self._create(name, volume, image)
                mount = ":".join(part for part in (name, volume.target, volume.options) if part)
            else:
                continue
            mounts.append(mount)
            if tree_dir is None and local:
                tree_dir = f"{volume.target.rstrip('/')}/{self._runner}/{self._commit}/{RUN_TREE_PREFIX}{tree}"
        return mounts, tree_dir

    def _create(self, name: str, volume: Volume, image: str) -> None:
        """First use of an anonymous volume: hand it to the runner's user (docker makes new volumes root's)."""
        with self._lock:
            if name in self._made:
                return
            self._made.add(name)
        if self._program == EXECUTOR_PODMAN:
            return  # rootless podman: the volume already belongs to the mapped user
        owner = f"{os.getuid()}:{os.getgid()}"
        command = [self._program, "run", "--rm", "--user", CONTAINER_ROOT_USER, "--volume", f"{name}:{volume.target}"]
        command += [image, "chown", owner, volume.target]
        if subprocess.run(command).returncode != 0:
            raise ContainerError(f"could not prepare the volume {name!r}: {image} needs a `chown` program")

    def __call__(self, context: Context, name: str, image: str, tree: str, local: bool) -> None:
        context.logger.info("Job %s runs in a container of %s (%s)", name, image, self._program)
        mounts, tree_dir = self._mounts(tree, local, image)
        command = container_command(
            self._program,
            image,
            name,
            context,
            self._repo_path,
            self._commit,
            self._run_dir,
            mounts,
            tree_dir,
            self._pyci_dir,
            self._options,
        )
        try:
            returncode = subprocess.run(command).returncode
        except OSError as error:
            raise ContainerError(f"cannot run {self._program!r} for job {name!r}: {error}") from error
        if returncode != 0:
            raise ContainerError(f"the container of job {name!r} ({image}) exited with status {returncode}")

    def cleanup(self) -> None:
        """Remove the anonymous volumes of this tree; one that cannot be removed is reported, not raised."""
        for name in sorted(self._made):
            result = subprocess.run([self._program, "volume", "rm", "--force", name], capture_output=True)
            if result.returncode != 0:
                logging.getLogger(LOGGER_FRAMEWORK).warning("Could not remove the volume %s", name)
        self._made.clear()
