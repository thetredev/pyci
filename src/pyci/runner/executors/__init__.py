"""Executors decide where and how a job runs, as in GitLab Runner."""

from pyci.constants import EXECUTOR_LOCAL
from pyci.runner.executors.base import Executor, JobResult
from pyci.runner.executors.local import LocalExecutor

EXECUTORS: dict[str, type[Executor]] = {EXECUTOR_LOCAL: LocalExecutor}

__all__ = ["EXECUTORS", "Executor", "JobResult", "LocalExecutor"]
