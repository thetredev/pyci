"""Polling loop: watch configured repositories and hand new commits to a job callback."""

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from pyci.constants import LOGGER_RUNNER
from pyci.runner.config import Config, RunnerConfig
from pyci.runner.git import remote_head
from pyci.runner.presence import Availability

logger = logging.getLogger(LOGGER_RUNNER)


@dataclass(frozen=True, slots=True)
class Job:
    runner: RunnerConfig
    commit: str


type JobCallback = Callable[[Job], None]
type HeadResolver = Callable[[str, str], str | None]


class Poller:
    def __init__(
        self,
        config: Config,
        on_job: JobCallback,
        resolve_head: HeadResolver = remote_head,
        availability: Availability | None = None,
    ) -> None:
        self._availability = availability
        self._config = config
        self._on_job = on_job
        self._resolve_head = resolve_head
        self._last_seen: dict[str, str] = {}
        self._pool = ThreadPoolExecutor(max_workers=config.concurrent)
        self._stop = threading.Event()
        self._wake = threading.Event()  # set to poll now instead of waiting for the next check

    def poll_once(self) -> list[Job]:
        """Check every runner once and submit a job for each new commit."""
        submitted: list[Job] = []
        for runner in self._config.runners:
            try:
                head = self._resolve_head(runner.url, runner.branch)
            except Exception:
                logger.exception("Polling %s failed", runner.name)
                continue
            if head is None or self._last_seen.get(runner.name) == head:
                continue
            self._last_seen[runner.name] = head
            job = Job(runner, head)
            self._pool.submit(self._run_job, job)
            submitted.append(job)
        return submitted

    def wake(self) -> None:
        """Poll now: someone (the coordinator, through the listener) is waiting for this runner to start a run."""
        self._wake.set()

    def _run_job(self, job: Job) -> None:
        if self._availability is not None:
            self._availability.started(job.commit)
        try:
            self._on_job(job)
        except Exception:
            logger.exception("Job %s@%s crashed", job.runner.name, job.commit)
        finally:
            if self._availability is not None:
                self._availability.finished()

    def run_forever(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            self.poll_once()
            self._wake.wait(self._config.check_interval)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._pool.shutdown(wait=True)
