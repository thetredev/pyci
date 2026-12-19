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

### Git settings

GitLab Runner's `GIT_STRATEGY`, `GIT_DEPTH`, `GIT_SUBMODULE_STRATEGY` and `GIT_SUBMODULE_DEPTH` are set
from Python instead of environment variables, per job or pipeline-wide (a job's own settings override
the pipeline-wide ones, field by field):

```python
import pyci

pyci.git.depth = 20  # pipeline-wide
pyci.git.submodules.strategy = pyci.git.submodules.NORMAL


@pyci.job.git.strategy(pyci.git.CLONE)  # these decorators also declare the job
@pyci.job.git.depth(1)
@pyci.job.git.submodules.strategy(pyci.git.submodules.RECURSIVE)
@pyci.job.git.submodules.depth(1)
def x(ctx): ...  # ctx.repo_path is x's own workspace
```

- Strategies: `pyci.git.CLONE` (fresh clone every run), `FETCH` (default; reuse the workspace and fetch,
  cloning when it does not exist; untracked files are cleaned), `NONE` (reuse the workspace untouched, no git
  operations) and `EMPTY` (a new empty directory). Submodules: `pyci.git.submodules.NONE` (default), `NORMAL`,
  `RECURSIVE`. Depth is an int; `None` or `0` means full history. Values must be these constants/ints.
- A job with any git setting (its own or pipeline-wide) gets its own workspace,
  `<builds_dir>/<runner>/workspaces/<job name>`, which persists across commits (that is what makes `FETCH`
  and `NONE` useful). `ctx.repo_path` points there, while `ctx.data`, `ctx.variables` and `ctx.logger` stay
  shared. Jobs without any git setting use the run's shared checkout, as before. Setting
  `pyci.git.*` therefore moves every job into a workspace.
- The shared checkout is what `ci.py` is loaded from, so it is made before any setting can be read and is
  not affected by them. Runs of the same runner that overlap in time share its workspaces.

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
