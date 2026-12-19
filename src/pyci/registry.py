"""Registry: user code subscribes to lifecycle events with `on` and declares jobs with `job`."""

import os
import time
from collections import defaultdict
from collections.abc import Callable, Collection
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import replace
from pathlib import Path
from typing import Any, overload

from pyci.context import Context
from pyci.events import Event, EventType
from pyci.git_settings import (
    GitConfig,
    GitSettings,
    GitStrategy,
    ResolvedGitSettings,
    SettingsBox,
    SubmoduleStrategy,
)

type Handler = Callable[[Context, Event], None]
type JobFunction = Callable[[Context], None]
type Need = JobFunction | str
type WorkspacePreparer = Callable[[str, ResolvedGitSettings, Context], Path]


class DependencyError(Exception):
    """Raised when job dependencies reference an unknown job or form a cycle."""


def _name(function: object) -> str:
    return getattr(function, "__name__", repr(function))


_NEEDS_ATTRIBUTE = "__pyci_needs__"


class JobSubmodules:
    """`job.git.submodules`: per-job submodule settings; each decorator also declares the job."""

    def __init__(self, registry: Registry) -> None:
        self._registry = registry

    def strategy(self, value: SubmoduleStrategy) -> Callable[[JobFunction], JobFunction]:
        return self._registry._git_decorator(submodule_strategy=value)

    def depth(self, value: int | None) -> Callable[[JobFunction], JobFunction]:
        return self._registry._git_decorator(submodule_depth=value)


class JobGit:
    """`job.git`: per-job git settings; each decorator also declares the job."""

    def __init__(self, registry: Registry) -> None:
        self._registry = registry
        self.submodules = JobSubmodules(registry)

    def strategy(self, value: GitStrategy) -> Callable[[JobFunction], JobFunction]:
        return self._registry._git_decorator(strategy=value)

    def depth(self, value: int | None) -> Callable[[JobFunction], JobFunction]:
        return self._registry._git_decorator(depth=value)


class JobDecorator:
    """`registry.job`: usable as `@job`, `@job()` and `@job.needs(...)`."""

    def __init__(self, registry: Registry) -> None:
        self._registry = registry
        self.git = JobGit(registry)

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
        self._job_git: dict[str, GitSettings] = {}
        self._git_defaults = SettingsBox()
        self.git = GitConfig(self._git_defaults)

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
            if self._jobs[name][0] is function:
                return function  # stacked decorators (`job.needs`, `job.git.*`) declare the same job once
            raise ValueError(f"job {name!r} is already registered")
        self._jobs[name] = (function, getattr(function, _NEEDS_ATTRIBUTE, ()))
        return function

    def _git_decorator(self, **changes: Any) -> Callable[[JobFunction], JobFunction]:
        def decorator(function: JobFunction) -> JobFunction:
            current = self._job_git.get(_name(function), GitSettings())
            updated = replace(current, **changes)  # validates the values
            self._register_job(function)
            self._job_git[_name(function)] = updated
            return function

        return decorator

    def git_settings_for(self, name: str) -> ResolvedGitSettings | None:
        """The job's effective git settings (its own over the pipeline-wide ones), or None if none were set."""
        merged = self._job_git.get(name, GitSettings()).merged_over(self._git_defaults.value)
        return merged.resolve() if merged.is_set else None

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

    def job_trees(self) -> list[list[str]]:
        """Group the jobs into trees: jobs connected through `needs` (in either direction) form one tree.

        Trees are ordered by their first declared job; the jobs of a tree are in declaration order.
        """
        needs = self._resolve_needs()
        names = [name for name, _ in self.jobs_in_order()]
        parent = {name: name for name in names}

        def find(name: str) -> str:
            while parent[name] != name:
                parent[name] = parent[parent[name]]
                name = parent[name]
            return name

        for name, needed in needs.items():
            for need in needed:
                parent[find(name)] = find(need)
        trees: dict[str, list[str]] = {}
        for name in self._jobs:  # declaration order
            trees.setdefault(find(name), []).append(name)
        return list(trees.values())

    def run_jobs(
        self,
        context: Context,
        max_workers: int | None = None,
        prepare: WorkspacePreparer | None = None,
        only: Collection[str] | None = None,
    ) -> int:
        """Run the jobs in parallel threads, each starting as soon as all its `needs` have finished.

        After the first failure no new job starts; jobs already running finish, then that first
        exception is raised. Returns how many jobs completed successfully.

        A job with git settings runs in a workspace made by `prepare(name, settings, context)` (its
        Context has that path as `repo_path`); without `prepare`, or without settings, it runs in `context`.
        `only` restricts the run to those jobs, which must include everything they need (e.g. one tree).
        """
        ordered = self.jobs_in_order()  # validates names and cycles before anything runs
        needs = self._resolve_needs()
        if only is not None:
            unknown = set(only) - set(self._jobs)
            if unknown:
                raise DependencyError(f"unknown jobs: {sorted(unknown)}")
            missing = {need for name in only for need in needs[name]} - set(only)
            if missing:
                raise DependencyError(f"jobs {sorted(only)} also need {sorted(missing)}")
            ordered = [(name, function) for name, function in ordered if name in only]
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
                        git = self.git_settings_for(name) if prepare is not None else None
                        running[pool.submit(_run_job, context, name, functions[name], git, prepare)] = name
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


def _run_job(
    context: Context,
    name: str,
    function: JobFunction,
    git: ResolvedGitSettings | None,
    prepare: WorkspacePreparer | None,
) -> None:
    context.logger.info("Job %s started", name)
    begin = time.monotonic()
    try:
        if git is not None and prepare is not None:
            context.logger.info("Job %s workspace: %s", name, git)
            context = context.for_job(prepare(name, git, context))
        function(context)
    except BaseException:
        context.logger.error("Job %s finished: failed after %.2fs", name, time.monotonic() - begin)
        raise
    context.logger.info("Job %s finished: success after %.2fs", name, time.monotonic() - begin)


default_registry = Registry()
on = default_registry.on
job = default_registry.job
needs = default_registry.needs
git = default_registry.git
