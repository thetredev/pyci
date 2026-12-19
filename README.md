# PyCI

A CI/CD system powered by native Python. The runner and the user's pipeline are both
applications built on the same `pyci` framework.

## User pipeline

Put a `ci.py` at the repository root and declare jobs. A job is a function taking the `Context`;
`needs` lists the jobs that must run first, by function or by name (names allow forward references).
Use `@pyci.job.needs(...)`, or stack `@pyci.job` over `@pyci.needs(...)`:

```python
import pyci


@pyci.job
def lint(ctx): ...


@pyci.job.needs(lint)
def test(ctx): ...


@pyci.job
@pyci.needs(lint, test)
def report(ctx): ...


@pyci.job.needs("test")
def publish(ctx): ...
```

`@pyci.job` and `@pyci.job()` are equivalent. Jobs run in parallel threads: a job starts as soon as
all its `needs` have finished, so independent jobs run concurrently (at most `min(32, CPUs + 4)` at a
time). Jobs must therefore be thread-safe, and their output interleaves in `job.log`. Each job logs
`Job <name> started` and `Job <name> finished: success|failed after <seconds>s`.

After the first failure no new job starts, running jobs finish, and the run fails. An unknown
dependency, a cycle or a duplicate job name fails the run (`pyci.DependencyError` / `ValueError`).

`ctx.data` (default `None`, any type) hands data from a job to the jobs that need it: one job assigns
it, later jobs read, change or remove it. It is one shared object, so only touch it in jobs ordered
by `needs`; independent jobs running in parallel must not race on it.

Lifecycle hooks subscribe with `@pyci.on(EventType.JOB_STARTED)` / `@pyci.on(EventType.JOB_FINISHED)`
(`(ctx, event)` handlers). `job_started` fires before the jobs; `job_finished` always fires, with
`status` (`success` | `failed`) in its payload.

## Runner

```sh
uv run pyci-runner register --name pyci --url <git-url> --branch main
uv run pyci-runner run
```

`config.toml` follows GitLab Runner's layout: `concurrent`, `check_interval`, `builds_dir`
and one `[[runners]]` entry per watched repository. The runner polls each branch and starts
a job for every new commit. Logs land in `builds/<runner>/<commit>/job.log`.

## Development

```sh
uv sync
uv run pytest          # includes coverage
uv run ruff check . && uv run ruff format --check .
uv run ty check
```
