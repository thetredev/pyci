"""Event model: the unit of communication between runner and user code."""

from dataclasses import dataclass, field
from enum import StrEnum


class EventType(StrEnum):
    """Lifecycle events the runner fires while executing a job."""

    JOB_STARTED = "job_started"
    BUILD = "build"
    TEST = "test"
    PUBLISH = "publish"
    JOB_FINISHED = "job_finished"


@dataclass(frozen=True, slots=True)
class Event:
    type: EventType
    payload: dict[str, object] = field(default_factory=dict)
