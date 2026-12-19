from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pyci.runner.poller import Job


@dataclass(frozen=True, slots=True)
class JobResult:
    success: bool
    log_path: Path


class Executor(Protocol):
    def __init__(self, builds_dir: Path) -> None: ...

    def run(self, job: Job) -> JobResult: ...
