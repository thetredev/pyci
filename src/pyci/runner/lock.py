"""Exclusive lock on a run directory, keyed by (runner, commit).

Two runs of the same runner on the same commit would use the same directory
(`builds_dir/<runner>/<commit>`), so only one may run: the other is skipped, not queued. The lock is an
`flock` on a file in that directory, so it works across threads and across runner processes, and the
operating system releases it if the holder dies.
"""

import fcntl
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from pyci.constants import LOCK_FILE


@contextmanager
def try_commit_lock(run_dir: Path) -> Generator[bool]:
    """Try to take the exclusive lock of `run_dir` (created if needed) without waiting.

    Yields True while the lock is held by the caller, or False if another run holds it.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / LOCK_FILE).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
