"""Dispatch: which runner runs which job. The framework asks a `Dispatcher`; the runner provides one.

Without a dispatcher every job runs in the process that schedules it. With one, a job is first *claimed*: the runner
that gets the claim runs it, every other runner waits for its outcome, so a pipeline can be spread over a fleet.
"""

from collections.abc import Collection
from typing import Protocol

from pyci.dependency import NeedState


class NoRunnerError(Exception):
    """No runner has the tags a job asks for."""


class RemoteJobError(Exception):
    """A job that another runner ran did not succeed."""


class Dispatcher(Protocol):
    def claim(self, job: str, tags: tuple[str, ...], tree: str = "", tree_tags: tuple[str, ...] = ()) -> bool:
        """True if this process runs `job`, False if another runner owns it. Raises `NoRunnerError` if none can.

        `tree` names the job's job tree and `tree_tags` are all tags its jobs ask for: a runner that has them all
        is preferred for every job of the tree, so the whole tree can run on one runner.
        """
        ...

    def owns_tree(self, tree: str) -> bool:
        """True if this process runs every job of `tree`, so its jobs can share data locally (see `claim`)."""
        ...

    def wait(self, job: str) -> NeedState | None:
        """Block until a job owned by another runner ended: its state, or None if it never ran."""
        ...

    def report(self, job: str, state: NeedState, tree: str) -> None:
        """Tell the other runners how a job this process ran ended; `tree` is its file store directory."""
        ...


class StandaloneDispatcher:
    """A lone runner: it runs every job whose tags it has all of, and nothing else exists to take the others."""

    def __init__(self, tags: Collection[str]) -> None:
        self._tags = frozenset(tags)

    def claim(self, job: str, tags: tuple[str, ...], tree: str = "", tree_tags: tuple[str, ...] = ()) -> bool:
        missing = [tag for tag in tags if tag not in self._tags]
        if missing:
            raise NoRunnerError(f"job {job!r} needs the tags {list(tags)}, this runner has {sorted(self._tags)}")
        return True

    def owns_tree(self, tree: str) -> bool:
        return True  # there is no other runner

    def wait(self, job: str) -> NeedState | None:
        raise RuntimeError(f"job {job!r} is not owned by another runner: there is none")

    def report(self, job: str, state: NeedState, tree: str) -> None:
        """Nobody to tell."""
