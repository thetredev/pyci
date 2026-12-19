"""Conditional `needs`: `failed(x)` / `succeeded(x)` wrap a job reference with the outcome it must have."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from pyci.context import Context

type JobFunction = Callable[[Context], None]
type JobReference = JobFunction | str


class NeedState(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Dependency:
    """A needed job (function or name) together with the outcome it must have for the needing job to run."""

    job: JobReference
    state: NeedState


def failed(job: JobReference) -> Dependency:
    """The needing job runs only if `job` failed (and then handles that failure for the run)."""
    return Dependency(job, NeedState.FAILED)


def succeeded(job: JobReference) -> Dependency:
    """The needing job runs only if `job` succeeded; unlike a plain need, `job` failing does not fail the run."""
    return Dependency(job, NeedState.SUCCESS)
