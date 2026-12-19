"""Registry: user code subscribes to lifecycle hooks with `on` and declares jobs with `job`."""

import os
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, overload

from pyci.artifacts import ArtifactDownload, ArtifactTransport, ArtifactUpload, fetch, publish
from pyci.constants import REGISTRY_EXTRA_THREADS, REGISTRY_MAX_THREADS
from pyci.context import Context
from pyci.dependency import Dependency, JobFunction, NeedState
from pyci.dispatch import Dispatcher, RemoteJobError
from pyci.git_settings import (
    GitConfig,
    GitSettings,
    GitStrategy,
    ResolvedGitSettings,
    SettingsBox,
    SubmoduleStrategy,
)
from pyci.hooks import Hook, HookType

type Handler = Callable[[Context, Hook], None]
type Need = JobFunction | str | Dependency
type WorkspacePreparer = Callable[[str, ResolvedGitSettings, Context], Path]
# Runs a job in a container: (context, job name, image, job tree, whether the whole tree runs on this runner). The
# runner provides it, the framework only calls it.
type ContainerRunner = Callable[[Context, str, str, str, bool], None]
type ArtifactFiles = Mapping[str, Sequence[str]]  # zip name -> files of the file store
type Step = Callable[[JobFunction], object]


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


class JobStack:
    """A job decorator that chains: `@job.tags("docker").image("alpine:3.25").artifacts({"a.zip": ["a.txt"]})`.

    Every call returns a new stack. Applying the stack to a function declares the job and runs the steps in order.
    """

    def __init__(self, registry: Registry, steps: tuple[Step, ...] = ()) -> None:
        self._registry = registry
        self._steps = steps

    def __call__(self, function: JobFunction) -> JobFunction:
        self._registry._register_job(function)
        for step in self._steps:
            step(function)
        return function

    def tags(self, *tags: str) -> JobStack:
        """The job runs only on runners that have all these tags."""
        return JobStack(self._registry, (*self._steps, self._registry._tags_step(tags)))

    def image(self, image: str) -> JobStack:
        """The image the job runs in: a container spawned by the docker or podman executor."""
        return JobStack(self._registry, (*self._steps, self._registry._image_step(image)))

    def artifacts(self, files: ArtifactFiles) -> JobStack:
        """Publish zips of files of the job's file store once the job succeeded: `{"abc.zip": ["abc.txt"]}`."""
        return JobStack(self._registry, (*self._steps, self._registry._uploads_step(files)))

    def needs(self, *needs: Need) -> NeedsStack:
        """Declare needed jobs; `.artifacts(...)` after this takes artifacts from them."""
        return NeedsStack(self._registry, (*self._steps, self._registry.needs(*needs)), needs)


class NeedsStack(JobStack):
    """A stack that just declared `needs(...)`: its `artifacts(...)` downloads from the needed jobs."""

    def __init__(self, registry: Registry, steps: tuple[Step, ...], needed: tuple[Need, ...]) -> None:
        super().__init__(registry, steps)
        self._needed = needed

    def artifacts(self, files: ArtifactFiles) -> JobStack:
        """Take zips from the needed jobs into the job's file store before it starts: `{"abc.zip": ["abc.txt"]}`."""
        return JobStack(self._registry, (*self._steps, self._registry._downloads_step(self._needed, files)))


class JobDecorator:
    """`registry.job`: usable as `@job`, `@job()`, `@job.needs(...)`, `@job.tags(...)` and chains of those."""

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

    def needs(self, *needs: Need) -> NeedsStack:
        """Declare a job that needs the given jobs: shorthand for `@job` plus `@needs(...)`."""
        return JobStack(self._registry).needs(*needs)

    def tags(self, *tags: str) -> JobStack:
        return JobStack(self._registry).tags(*tags)

    def image(self, image: str) -> JobStack:
        return JobStack(self._registry).image(image)

    def artifacts(self, files: ArtifactFiles) -> JobStack:
        return JobStack(self._registry).artifacts(files)


class Registry:
    def __init__(self) -> None:
        self.job = JobDecorator(self)
        self._handlers: defaultdict[HookType, list[Handler]] = defaultdict(list)
        self._jobs: dict[str, tuple[JobFunction, tuple[Need, ...]]] = {}
        self._job_git: dict[str, GitSettings] = {}
        self._job_tags: dict[str, tuple[str, ...]] = {}
        self._job_images: dict[str, str] = {}
        self._job_uploads: dict[str, dict[str, tuple[str, ...]]] = {}
        self._job_downloads: dict[str, list[_DownloadDeclaration]] = {}
        self._git_defaults = SettingsBox()
        self.git = GitConfig(self._git_defaults)

    def on(self, hook_type: HookType) -> Callable[[Handler], Handler]:
        """Subscribe a handler to a lifecycle hook (`job_started`, `job_finished`)."""

        def decorator(handler: Handler) -> Handler:
            self._handlers[hook_type].append(handler)
            return handler

        return decorator

    def handlers_for(self, hook_type: HookType) -> list[Handler]:
        return list(self._handlers[hook_type])

    def dispatch(self, context: Context, hook: Hook) -> int:
        """Run all handlers for the hook in registration order; return how many ran."""
        handlers = self.handlers_for(hook.type)
        for handler in handlers:
            handler(context, hook)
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

    def _tags_step(self, tags: tuple[str, ...]) -> Step:
        for tag in tags:
            if not isinstance(tag, str) or not tag.strip() or tag != tag.strip():
                raise ValueError(f"a tag must be a non-empty string without surrounding spaces, got {tag!r}")

        def step(function: JobFunction) -> None:
            known = self._job_tags.get(_name(function), ())
            self._job_tags[_name(function)] = (*known, *(tag for tag in dict.fromkeys(tags) if tag not in known))

        return step

    def _image_step(self, image: str) -> Step:
        if not isinstance(image, str) or not image.strip():
            raise ValueError(f"an image must be a non-empty string, got {image!r}")

        def step(function: JobFunction) -> None:
            known = self._job_images.setdefault(_name(function), image)
            if known != image:
                raise ValueError(f"job {_name(function)!r} already has the image {known!r}, not {image!r}")

        return step

    def _uploads_step(self, files: ArtifactFiles) -> Step:
        checked = _check_artifacts(files)

        def step(function: JobFunction) -> None:
            self._job_uploads.setdefault(_name(function), {}).update(checked)

        return step

    def _downloads_step(self, needed: tuple[Need, ...], files: ArtifactFiles) -> Step:
        declaration = _DownloadDeclaration(needed, _check_artifacts(files))

        def step(function: JobFunction) -> None:
            self._job_downloads.setdefault(_name(function), []).append(declaration)

        return step

    def job_tags(self, name: str) -> tuple[str, ...]:
        """The tags a runner must all have to run the job (none: any runner)."""
        return self._job_tags.get(name, ())

    def call_job(self, name: str, context: Context) -> None:
        """Call the function of one job with `context`: no needs, claims or artifacts (a container's job)."""
        if name not in self._jobs:
            raise DependencyError(f"unknown job: {name!r}")
        self._jobs[name][0](context)

    def job_image(self, name: str) -> str | None:
        """The image the job asked for, or None."""
        return self._job_images.get(name)

    def artifact_plan(self, name: str) -> ArtifactPlan:
        """What the job publishes and takes, with every download matched to the needed job that publishes it."""
        uploads = tuple(ArtifactUpload(zip_name, files) for zip_name, files in self._job_uploads.get(name, {}).items())
        downloads: list[ArtifactDownload] = []
        for declaration in self._job_downloads.get(name, []):
            sources: list[str] = []
            for need in declaration.sources:
                reference = need.job if isinstance(need, Dependency) else need
                if isinstance(need, Dependency) and need.state is NeedState.FAILED:
                    raise DependencyError(f"job {name!r} cannot take artifacts from a job it only runs after a failure")
                sources.append(reference if isinstance(reference, str) else _name(reference))
            sources = list(dict.fromkeys(sources))  # the same job named twice is still one job
            for zip_name, files in declaration.files.items():
                producers = [source for source in sources if zip_name in self._job_uploads.get(source, {})]
                if not producers:
                    raise DependencyError(
                        f"job {name!r} takes artifact {zip_name!r}, but none of {sources} publishes it"
                    )
                if len(producers) > 1:
                    raise DependencyError(f"job {name!r} takes artifact {zip_name!r}, but {producers} all publish it")
                downloads.append(ArtifactDownload(producers[0], zip_name, files))
        return ArtifactPlan(uploads, tuple(downloads))

    def git_settings_for(self, name: str) -> ResolvedGitSettings | None:
        """The job's effective git settings (its own over the pipeline-wide ones), or None if none were set."""
        merged = self._job_git.get(name, GitSettings()).merged_over(self._git_defaults.value)
        return merged.resolve() if merged.is_set else None

    def _resolve_dependencies(self) -> dict[str, list[tuple[str, NeedState]]]:
        """Map every job to (needed job name, required state); raise DependencyError on unknown jobs."""
        resolved: dict[str, list[tuple[str, NeedState]]] = {}
        for name, (_, declared) in self._jobs.items():
            dependencies: list[tuple[str, NeedState]] = []
            for need in declared:
                state = need.state if isinstance(need, Dependency) else NeedState.SUCCESS
                reference = need.job if isinstance(need, Dependency) else need
                target = reference if isinstance(reference, str) else _name(reference)
                if target not in self._jobs or (
                    not isinstance(reference, str) and self._jobs[target][0] is not reference
                ):
                    raise DependencyError(f"job {name!r} needs {target!r}, which is not a registered job")
                dependencies.append((target, state))
            resolved[name] = dependencies
        return resolved

    def _tolerated_failures(self, dependencies: dict[str, list[tuple[str, NeedState]]]) -> set[str]:
        """Jobs whose failure is handled and so does not fail the run.

        These are jobs with a `failed(...)` need (they handle another job's failure) and jobs that are
        explicitly listened to with `succeeded(...)` or `failed(...)` (the outcome is expected and handled).
        A job that is also needed plainly is not tolerated: that declaration falls back to failing the run.
        """
        tolerated = {name for name, deps in dependencies.items() if any(state is NeedState.FAILED for _, state in deps)}
        fails_run: set[str] = set()
        for _, declared in self._jobs.values():
            for need in declared:
                reference = need.job if isinstance(need, Dependency) else need
                target = reference if isinstance(reference, str) else _name(reference)
                if not isinstance(need, Dependency):
                    fails_run.add(target)
                else:
                    tolerated.add(target)
        return tolerated - fails_run

    def _resolve_needs(self) -> dict[str, list[str]]:
        """Map every job to the names of the jobs it needs, whatever the required state."""
        return {name: [target for target, _ in deps] for name, deps in self._resolve_dependencies().items()}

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

    @staticmethod
    def _settle(
        pending: list[str],
        dependencies: dict[str, list[tuple[str, NeedState]]],
        outcomes: dict[str, NeedState | None],
    ) -> list[str]:
        """Mark pending jobs whose needs are resolved but unmet as skipped; return those ready to start."""
        ready: list[str] = []
        changed = True
        while changed:
            changed = False
            ready = []
            for name in list(pending):
                needed = dependencies[name]
                if not all(target in outcomes for target, _ in needed):
                    continue
                if all(outcomes[target] is state for target, state in needed):
                    ready.append(name)
                else:
                    pending.remove(name)
                    outcomes[name] = None
                    changed = True
        return ready

    def run_jobs(
        self,
        context: Context,
        max_workers: int | None = None,
        prepare: WorkspacePreparer | None = None,
        only: Collection[str] | None = None,
        dispatcher: Dispatcher | None = None,
        artifacts: ArtifactTransport | None = None,
        containers: ContainerRunner | None = None,
    ) -> int:
        """Run the jobs in parallel threads, each starting as soon as all its `needs` have finished.

        After the first failure no new job starts; jobs already running finish, then that first
        exception is raised. Returns how many jobs completed successfully.

        `failed(x)` needs are the exception: such a job runs once its needs are resolved and `x` failed,
        even after a failure, and is skipped if `x` succeeded or was itself skipped. A failure of a job
        with a `failed(...)` need is handled by it and does not fail the run; any other failure does.
        Likewise a job that is needed only explicitly via `succeeded(...)` / `failed(...)` may fail without
        failing the run; a plain `needs(job)` anywhere makes `job` failing fail the run.

        A job with git settings runs in a workspace made by `prepare(name, settings, context)` (its
        Context has that path as `repo_path`); without `prepare`, or without settings, it runs in `context`.
        `only` restricts the run to those jobs, which must include everything they need (e.g. one tree).

        With a `dispatcher` every job is claimed first: a job another runner owns is not run here, its outcome
        is awaited and counts like a local one (a failure there fails this run too). `artifacts` moves the zips
        that jobs publish and take. When the dispatcher says this runner runs every job of a job tree, that tree
        shares its file store locally and its artifacts are neither uploaded nor downloaded; declaring artifacts
        without a transport is an error unless there is a dispatcher (a lone runner owns all its trees). A job that
        declares an image is run by `containers(context, name, image, tree, local)` instead of being called here
        (after its workspace and downloads); without `containers` such a job fails.
        """
        ordered = self.jobs_in_order()  # validates names and cycles before anything runs
        dependencies = self._resolve_dependencies()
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
        plans = {name: self.artifact_plan(name) for name in functions}  # validates the artifact declarations
        if artifacts is None and dispatcher is None:
            wanting = [name for name, plan in plans.items() if plan.uploads or plan.downloads]
            if wanting:
                raise DependencyError(f"jobs {wanting} declare artifacts, but there is no coordinator to move them")
        trees = {name: tree[0] for tree in self.job_trees() for name in tree}
        tree_tags = {
            tree[0]: tuple(sorted({tag for name in tree for tag in self.job_tags(name)})) for tree in self.job_trees()
        }
        pending = [name for name, _ in ordered]
        done: set[str] = set()
        outcomes: dict[str, NeedState | None] = {}  # None: skipped
        tolerated = self._tolerated_failures(dependencies)
        handlers = {name for name, deps in dependencies.items() if any(state is NeedState.FAILED for _, state in deps)}
        running: dict[Future[NeedState | None], str] = {}
        failure: BaseException | None = None

        limit = max_workers or min(REGISTRY_MAX_THREADS, (os.cpu_count() or 1) + REGISTRY_EXTRA_THREADS)
        with ThreadPoolExecutor(max_workers=limit) as pool:
            while pending or running:
                ready = self._settle(pending, dependencies, outcomes)
                if failure is not None:
                    ready = [name for name in ready if name in handlers]
                if ready:
                    for name in ready[: limit - len(running)]:
                        pending.remove(name)
                        git = self.git_settings_for(name) if prepare is not None else None
                        running[
                            pool.submit(
                                _execute,
                                context,
                                name,
                                functions[name],
                                git,
                                prepare,
                                plans[name],
                                self.job_tags(name),
                                dispatcher,
                                artifacts,
                                self.job_image(name),
                                containers,
                                trees[name],
                                tree_tags[trees[name]],
                            )
                        ] = name
                if not running:
                    break
                finished, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    name = running.pop(future)
                    error = future.exception()
                    if error is None:
                        outcomes[name] = future.result()  # None: it never ran (another runner skipped it)
                        if outcomes[name] is NeedState.SUCCESS:
                            done.add(name)
                    else:
                        outcomes[name] = NeedState.FAILED
                        if failure is None and name not in tolerated:
                            failure = error
        if failure is not None:
            raise failure
        return len(done)


def _execute(
    context: Context,
    name: str,
    function: JobFunction,
    git: ResolvedGitSettings | None,
    prepare: WorkspacePreparer | None,
    plan: ArtifactPlan,
    tags: tuple[str, ...],
    dispatcher: Dispatcher | None,
    artifacts: ArtifactTransport | None,
    image: str | None,
    containers: ContainerRunner | None,
    tree_name: str,
    tree_tags: tuple[str, ...],
) -> NeedState | None:
    """Run one job here, or wait for the runner that owns it; return how it ended (None: it never ran)."""
    if dispatcher is not None and not dispatcher.claim(name, tags, tree_name, tree_tags):
        return _await_remote(context, name, dispatcher)
    local = dispatcher is not None and dispatcher.owns_tree(tree_name)
    tree = context.file_store.root.name if context.file_store is not None else ""
    try:
        _run_job(
            context,
            name,
            function,
            git,
            prepare,
            plan,
            None if local else artifacts,
            image,
            containers,
            tree_name,
            local,
        )
    except BaseException:
        _report(context, dispatcher, name, NeedState.FAILED, tree)
        raise
    _report(context, dispatcher, name, NeedState.SUCCESS, tree)
    return NeedState.SUCCESS


def _await_remote(context: Context, name: str, dispatcher: Dispatcher) -> NeedState | None:
    context.logger.info("Job %s runs on another runner, waiting for it", name)
    state = dispatcher.wait(name)
    context.logger.info("Job %s finished elsewhere: %s", name, state.value if state is not None else "skipped")
    if state is NeedState.FAILED:
        raise RemoteJobError(f"job {name!r} failed on another runner")
    return state


def _report(context: Context, dispatcher: Dispatcher | None, name: str, state: NeedState, tree: str) -> None:
    if dispatcher is None:
        return
    try:
        dispatcher.report(name, state, tree)
    except Exception:  # the job's own result stands; the other runners will time out waiting for it
        context.logger.exception("Could not report job %s to the other runners", name)


def _run_job(
    context: Context,
    name: str,
    function: JobFunction,
    git: ResolvedGitSettings | None,
    prepare: WorkspacePreparer | None,
    plan: ArtifactPlan,
    artifacts: ArtifactTransport | None,
    image: str | None,
    containers: ContainerRunner | None,
    tree_name: str,
    local: bool,
) -> None:
    context.logger.info("Job %s started", name)
    begin = time.monotonic()
    try:
        if git is not None and prepare is not None:
            context.logger.info("Job %s workspace: %s", name, git)
            context = context.for_job(prepare(name, git, context))
        if (plan.downloads or plan.uploads) and artifacts is None and not local:
            raise RuntimeError(f"job {name!r} declares artifacts, but there is no coordinator to move them")
        if plan.downloads and artifacts is not None:
            fetch(artifacts, context.files, plan.downloads)
        if image is None:
            function(context)
        elif containers is None:
            raise RuntimeError(
                f"job {name!r} asks for the image {image!r}, but this runner's executor is not docker or podman"
            )
        else:
            containers(context, name, image, tree_name, local)
        if plan.uploads and artifacts is not None:
            publish(artifacts, context.files, name, plan.uploads)
    except BaseException:
        context.logger.error("Job %s finished: failed after %.2fs", name, time.monotonic() - begin)
        raise
    context.logger.info("Job %s finished: success after %.2fs", name, time.monotonic() - begin)


@dataclass(frozen=True, slots=True)
class _DownloadDeclaration:
    sources: tuple[Need, ...]
    files: dict[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class ArtifactPlan:
    """What one job publishes after it succeeded and takes before it starts."""

    uploads: tuple[ArtifactUpload, ...] = ()
    downloads: tuple[ArtifactDownload, ...] = ()


def _check_artifacts(files: ArtifactFiles) -> dict[str, tuple[str, ...]]:
    checked: dict[str, tuple[str, ...]] = {}
    for zip_name, members in files.items():
        if not isinstance(zip_name, str) or not zip_name or "/" in zip_name or zip_name.startswith("."):
            raise ValueError(f"an artifact name must be a plain file name like 'abc.zip', got {zip_name!r}")
        if isinstance(members, str) or not members or not all(isinstance(member, str) and member for member in members):
            raise ValueError(f"artifact {zip_name!r} needs a list of file names, got {members!r}")
        checked[zip_name] = tuple(members)
    return checked


default_registry = Registry()
on = default_registry.on
job = default_registry.job
needs = default_registry.needs
git = default_registry.git
