from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pyci.runner.poller import Job


@dataclass(frozen=True, slots=True)
class JobResult:
    success: bool
    log_path: Path
    skipped: bool = False  # the job did not run; `success` is False and `reason` says why
    reason: str | None = None


class Executor(Protocol):
    def __init__(self, builds_dir: Path, coordinator: str | None = None) -> None: ...

    def run(self, job: Job) -> JobResult: ...
