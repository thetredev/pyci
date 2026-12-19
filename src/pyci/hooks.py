"""Lifecycle hooks: what the runner fires around a run, and the payloads handlers receive."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class HookType(StrEnum):
    """Lifecycle hooks the runner fires around a run (`job_started` before the jobs, `job_finished` after)."""

    JOB_STARTED = "job_started"
    JOB_FINISHED = "job_finished"


class Payload(dict[str, Any]):
    """A `dict` whose keys are also readable as attributes: `payload.status` is `payload["status"]`.

    Lookup is plain `dict` access (no copying, no wrapping), so it costs next to nothing. A missing key raises
    `AttributeError` for attribute access and `KeyError` for subscripting. Attributes are read-only: build a new
    payload instead of assigning.
    """

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"payload has no key {name!r}") from None


@dataclass(frozen=True, slots=True)
class Hook:
    type: HookType
    payload: Payload = field(default_factory=Payload)
