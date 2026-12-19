"""Registry: user code subscribes to lifecycle events with `on` and declares jobs with `job`."""

import os
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import overload

from pyci.context import Context
from pyci.events import Event, EventType

type Handler = Callable[[Context, Event], None]
type JobFunction = Callable[[Context], None]
type Need = JobFunction | str


class DependencyError(Exception):
    """Raised when job dependencies reference an unknown job or form a cycle."""


def _name(function: object) -> str:
    return getattr(function, "__name__", repr(function))


_NEEDS_ATTRIBUTE = "__pyci_needs__"


class JobDecorator:
    """`registry.job`: usable as `@job`, `@job()` and `@job.needs(...)`."""

    def __init__(self, registry: Registry) -> None:
        self._registry = registry

    @overload
    def __call__(self, function: JobFunction) -> JobFunction: ...

    @overload
    def __call__(self) -> Callable[[JobFunction], JobFunction]: ...

    def __call__(self, function: JobFunction | None = None) -> JobFunction | Callable[[JobFunction], JobFunction]:
        """Declare a job named after the function."""
        if function is None:
            return self._registry._register_job
        return self._registry._register_job(function)

    def needs(self, *needs: Need) -> Callable[[JobFunction], JobFunction]:
        """Declare a job that needs the given jobs: shorthand for `@job` plus `@needs(...)`."""
        add_needs = self._registry.needs(*needs)

        def decorator(function: JobFunction) -> JobFunction:
            return self._registry._register_job(add_needs(function))

        return decorator


class Registry:
    def __init__(self) -> None:
        self.job = JobDecorator(self)
        self._handlers: defaultdict[EventType, list[Handler]] = defaultdict(list)
        self._jobs: dict[str, tuple[JobFunction, tuple[Need, ...]]] = {}

    def on(self, event_type: EventType) -> Callable[[Handler], Handler]:
        """Subscribe a handler to a lifecycle event (`job_started`, `job_finished`)."""

        def decorator(handler: Handler) -> Handler:
            self._handlers[event_type].append(handler)
            return handler

        return decorator

    def handlers_for(self, event_type: EventType) -> list[Handler]:
        return list(self._handlers[event_type])

    def dispatch(self, context: Context, event: Event) -> int:
        """Run all handlers for the event in registration order; return how many ran."""
        handlers = self.handlers_for(event.type)
        for handler in handlers:
            handler(context, event)
        return len(handlers)

    def needs(self, *needs: Need) -> Callable[[JobFunction], JobFunction]:
        """Declare which jobs (functions or names) must finish before the decorated job starts.

        Works below `@job` (`@job` then `@needs(...)` on the next line) or above it; repeated uses add up.
        """

        def decorator(function: JobFunction) -> JobFunction:
            combined = (*getattr(function, _NEEDS_ATTRIBUTE, ()), *needs)
            setattr(function, _NEEDS_ATTRIBUTE, combined)
            registered = self._jobs.get(_name(function))
            if registered is not None and registered[0] is function:
                self._jobs[_name(function)] = (function, combined)
            return function

        return decorator

    def _register_job(self, function: JobFunction) -> JobFunction:
        name = _name(function)
        if name in self._jobs:
            raise ValueError(f"job {name!r} is already registered")
        self._jobs[name] = (function, getattr(function, _NEEDS_ATTRIBUTE, ()))
        return function

    def _resolve_needs(self) -> dict[str, list[str]]:
        """Map every job to the names of the jobs it needs; raise DependencyError on unknown ones."""
        needs: dict[str, list[str]] = {}
        for name, (_, declared) in self._jobs.items():
            resolved: list[str] = []
            for need in declared:
                target = need if isinstance(need, str) else _name(need)
                if target not in self._jobs or (not isinstance(need, str) and self._jobs[target][0] is not need):
                    raise DependencyError(f"job {name!r} needs {target!r}, which is not a registered job")
                resolved.append(target)
            needs[name] = resolved
        return needs

    def jobs_in_order(self) -> list[tuple[str, JobFunction]]:
        """Jobs in a valid sequential order: declaration order, with each job's `needs` moved before it."""
        needs = self._resolve_needs()
        ordered: list[str] = []
        visiting: set[str] = set()

        def visit(name: str) -> None:
            if name in ordered:
                return
            if name in visiting:
                raise DependencyError(f"dependency cycle involving job {name!r}")
            visiting.add(name)
            for need in needs[name]:
                visit(need)
            visiting.discard(name)
            ordered.append(name)

        for name in self._jobs:
            visit(name)
        return [(name, self._jobs[name][0]) for name in ordered]

    def run_jobs(self, context: Context, max_workers: int | None = None) -> int:
        """Run the jobs in parallel threads, each starting as soon as all its `needs` have finished.

        After the first failure no new job starts; jobs already running finish, then that first
        exception is raised. Returns how many jobs completed successfully.
        """
        ordered = self.jobs_in_order()  # validates names and cycles before anything runs
        needs = self._resolve_needs()
        functions = dict(ordered)
        pending = [name for name, _ in ordered]
        done: set[str] = set()
        running: dict[Future[None], str] = {}
        failure: BaseException | None = None

        limit = max_workers or min(32, (os.cpu_count() or 1) + 4)
        with ThreadPoolExecutor(max_workers=limit) as pool:
            while pending or running:
                if failure is None:
                    ready = [name for name in pending if all(need in done for need in needs[name])]
                    for name in ready[: limit - len(running)]:
                        pending.remove(name)
                        running[pool.submit(_run_job, context, name, functions[name])] = name
                if not running:
                    break
                finished, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    name = running.pop(future)
                    error = future.exception()
                    if error is None:
                        done.add(name)
                    elif failure is None:
                        failure = error
        if failure is not None:
            raise failure
        return len(done)


def _run_job(context: Context, name: str, function: JobFunction) -> None:
    context.logger.info("Job %s started", name)
    begin = time.monotonic()
    try:
        function(context)
    except BaseException:
        context.logger.error("Job %s finished: failed after %.2fs", name, time.monotonic() - begin)
        raise
    context.logger.info("Job %s finished: success after %.2fs", name, time.monotonic() - begin)


default_registry = Registry()
on = default_registry.on
job = default_registry.job
needs = default_registry.needs
