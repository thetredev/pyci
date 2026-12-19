"""Lifecycle hooks: what the runner fires around a run, and the payloads handlers receive."""

from dataclasses import dataclass, field
from enum import StrEnum


class HookType(StrEnum):
    """Lifecycle hooks the runner fires around a run (`job_started` before the jobs, `job_finished` after)."""

    JOB_STARTED = "job_started"
    JOB_FINISHED = "job_finished"


@dataclass(frozen=True, slots=True)
class Hook:
    type: HookType
    payload: dict[str, object] = field(default_factory=dict)
