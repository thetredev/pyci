"""Executors: where a runner's jobs run. See `EXECUTORS` for the names a `config.toml` may use."""

from pyci.constants import EXECUTOR_DOCKER, EXECUTOR_LOCAL, EXECUTOR_PODMAN
from pyci.runner.executors.base import Executor, JobResult
from pyci.runner.executors.local import LocalExecutor

# The pipeline always runs where the runner runs. `docker` and `podman` only change how the jobs that declare an
# `image` run (in a container the pipeline spawns, see runner/container.py), which the worker decides from the
# executor name in `PYCI_EXECUTOR`, so all three use the same executor class.
EXECUTORS: dict[str, type[Executor]] = {
    EXECUTOR_LOCAL: LocalExecutor,
    EXECUTOR_DOCKER: LocalExecutor,
    EXECUTOR_PODMAN: LocalExecutor,
}

__all__ = ["EXECUTORS", "Executor", "JobResult", "LocalExecutor"]
