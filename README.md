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

### Reacting to failures

`pyci.failed(job)` makes a job run only if `job` failed; `pyci.succeeded(job)` runs it only if `job` succeeded.
They mix freely with plain needs:

```python
@pyci.job
def deploy(ctx): ...


@pyci.job.needs(pyci.failed(deploy))
def rollback(ctx): ...  # runs only if deploy failed
```

`rollback` is skipped when `deploy` succeeds (or is itself skipped). `failed(deploy)` declares that `deploy` failing
is expected and handled, so it does not fail the run, and neither does a failure inside `rollback`. Such a job may
start even after a failure elsewhere; ordinary jobs still do not.

`pyci.succeeded(job)` is the mirror image: the needing job runs only when `job` succeeded, and `job` failing
does *not* fail the run either. A plain `@pyci.job.needs(job)` also needs `job` to succeed, but `job` failing
fails the run, and it always wins: if a job is needed plainly anywhere, its failure fails the run, whatever else
declares `failed(job)` or `succeeded(job)`. A listening job's own failure counts as usual.

All three kinds of `needs` side by side, on one job:

```python
@pyci.job
def deploy(ctx): ...


@pyci.job.needs(deploy)
def smoke_test(ctx): ...  # plain


@pyci.job.needs(pyci.succeeded(deploy))
def announce(ctx): ...  # listens for success


@pyci.job.needs(pyci.failed(deploy))
def rollback(ctx): ...  # listens for failure
```

```mermaid
flowchart LR
    deploy(["deploy"])
    deploy -->|"needs(deploy)<br/>runs if deploy succeeded"| smoke_test["smoke_test"]
    deploy -->|"needs(succeeded(deploy))<br/>runs if deploy succeeded"| announce["announce"]
    deploy -->|"needs(failed(deploy))<br/>runs if deploy failed"| rollback["rollback"]
    deploy -. "deploy failed" .-> runfails{{"the run fails"}}
    deploy -. "deploy succeeded" .-> runok{{"the run succeeds"}}
    rollback -. "rollback failed: handled,<br/>does not change the result" .-> runok

    style runfails fill:#5c1f1f,stroke:#e5534b,color:#fff
    style runok fill:#1f4d2b,stroke:#3fb950,color:#fff
```

The dotted edges show the outcome of the run: `deploy` failing is what fails it, because a plain
`needs(deploy)` is declared. `rollback` exists to handle that failure, so `rollback` failing changes nothing.
(`smoke_test` and `announce` are ordinary jobs, so they failing after running would fail the run as well.)

What happens when `deploy` ends in either state, if that declaration is the only one on `deploy`:

| Declaration on `deploy` | `deploy` succeeds | `deploy` fails |
|---|---|---|
| `needs(deploy)` (plain) | job runs | job is skipped, **run fails** |
| `needs(succeeded(deploy))` | job runs | job is skipped, run does not fail |
| `needs(failed(deploy))` | job is skipped | job runs, run does not fail |

When several jobs declare something about the same `deploy`, a plain `needs(deploy)` anywhere wins: `deploy`
failing then fails the run (so in the example above it does, and `rollback` still runs). Without a plain
need (only `succeeded(...)` and/or `failed(...)`), `deploy` failing is treated as handled. A job that is itself
skipped (because something it needs did not end in the required state) never runs and does not fail the run.

After the first failure no new job starts (except handlers as above), running jobs finish, and the run fails. An unknown
dependency, a cycle or a duplicate job name fails the run (`pyci.DependencyError` / `ValueError`).

`ctx.data` (default `None`, any type) hands data from a job to the jobs that need it: one job assigns
it, later jobs read, change or remove it. It is one shared object, so only touch it in jobs ordered
by `needs`; independent jobs running in parallel must not race on it.

### Job trees and virtual environments

Jobs connected through `needs` (in either direction) form a *tree*; jobs that need nothing and are needed by
nothing are trees of their own. Every tree runs in its own process and its own virtual environment,
`<builds_dir>/<runner>/<commit>/venvs/tree-<first job>`, and all trees run in parallel:

```python
@pyci.job
def a(ctx): ...


@pyci.job.needs(a)
def b(ctx): ...  # tree 1: a and b share one venv, one process and `ctx.data`


@pyci.job
def c(ctx): ...  # tree 2


@pyci.job
def d(ctx): ...  # tree 3
```

```mermaid
flowchart LR
    subgraph tree1["tree 1: venvs/tree-a<br/>one process, shared ctx.data"]
        a["a (failed)"] -->|needs| b["b (skipped)"]
    end
    subgraph tree2["tree 2: venvs/tree-c"]
        c["c (succeeded)"]
    end
    subgraph tree3["tree 3: venvs/tree-d"]
        d["d (succeeded)"]
    end
    a -. "a failed: the rest of its tree is skipped,<br/>the other trees keep running" .-> runfails{{"the run fails"}}

    style a fill:#5c1f1f,stroke:#e5534b,color:#fff
    style runfails fill:#5c1f1f,stroke:#e5534b,color:#fff
    style c fill:#1f4d2b,stroke:#3fb950,color:#fff
    style d fill:#1f4d2b,stroke:#3fb950,color:#fff
```

The trees run in parallel and share nothing. Here `a` fails, so `b` never starts, but `c` and `d` run to the end;
the run still fails because a tree failed.

- The venv is made with `uv` (so `uv` must be on the runner's `PATH`): `uv sync` when the repository has a
  `pyproject.toml` (its dependencies end up in the venv), a bare `uv venv` otherwise. A `requirements.txt` next
  to `ci.py` is installed into the venv as well (`uv pip install -r`, after the sync, if there is one); a failing
  install fails the tree. PyCI itself is not
  installed: the runner's own `pyci` is put on `PYTHONPATH`, so pipeline and runner always use the same version.
- `job.log` records the whole run from the start: clone, fetch, checkout, each venv's creation, `uv sync`
  and `requirements.txt` installs (with `uv`'s own output), then the jobs.
- `ci.py` is imported in a venv with the project's dependencies both for discovery (the run venv,
  `venvs/run`) and inside each tree's venv, so it may import its dependencies (from `pyproject.toml` or
  `requirements.txt`) at module level. Every venv installs them again, which `uv`'s cache keeps cheap.
- `ctx.data` is shared within a tree only. A failing tree stops its own remaining jobs, the other trees keep
  running, and the run fails (`job_finished` with `status` `failed`).
- `job_started` and `job_finished` handlers run in the runner's process, not in a tree.
- Locking by commit: all directories of a run are keyed by the commit hash, so different commits, and
  different runners, run at the same time without ever sharing a directory. The one case that does share one,
  the same runner on the same commit twice (e.g. two runner processes, or a restart mid-run), is not allowed
  to overlap: the executor holds an exclusive `flock` on `<builds_dir>/<runner>/<commit>/run.lock` for the
  whole run, and a second run is **skipped** (not queued) with a warning such as
  `Job app@<commit> skipped: another run of runner 'app' on commit <commit> is already in progress`. The
  skipped run does not touch the directory, so the running job's `job.log` stays intact. Once the first run is
  over, the same commit can run again. The lock works across processes and is released by the OS if the holder
  dies. It relies on `fcntl`, so Windows is not supported.

### Files

`ctx.files` is a file store that the jobs of one tree share, for anything too big or too binary for
`ctx.data`:

```python
@pyci.job
def x(ctx):
    with ctx.files.open("abc.txt", "w") as f:
        f.write("test")


@pyci.job.needs(x)
def y(ctx):
    with ctx.files.open("abc.txt", "r") as f:
        ctx.logger.info(f.read())  # "test"
```

- `ctx.files.open(name, mode="a+", **kwargs)` is the builtin `open` on a file in the store. The default mode
  `"a+"` creates a missing file, always appends when writing and starts reading at the beginning, so the same
  call works for writing and for reading. Pass a mode for anything else (`"w"` replaces, `"rb"` reads bytes,
  `"r"` fails if the file is missing). Text defaults to UTF-8. Names are relative paths inside the store
  (subdirectories are created when writing); `..` and absolute paths are rejected. `ctx.files.path(name)`
  gives the location for tools that need a path.
- The store is `<builds_dir>/<runner>/<commit>/files/tree-<first job>/`: one per job tree (jobs of other trees
  cannot see it by name), emptied when the tree starts, and kept afterwards. The `job_started`/`job_finished`
  hooks share one store of their own (`files/hooks/`).
- Jobs that run in parallel inside a tree and touch the same file must coordinate themselves; use `needs`.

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
  `<builds_dir>/<runner>/<commit>/workspaces/<job name>`, which survives repeated runs of the same commit
  (that is what makes `FETCH` and `NONE` useful there). `ctx.repo_path` points there, while `ctx.data`, `ctx.variables` and `ctx.logger` stay
  shared. Jobs without any git setting use the run's shared checkout, as before. Setting
  `pyci.git.*` therefore moves every job into a workspace.
- The shared checkout is what `ci.py` is loaded from, so it is made before any setting can be read and is
  not affected by them. Everything a run creates lives under `<builds_dir>/<runner>/<commit>/`, so runs of different commits never
  touch each other's directories (see "Job trees").

### Running commands

`pyci.command(*args)` runs a command line and raises `subprocess.CalledProcessError` (failing the job) if it
fails. The arguments are joined with spaces and split like a POSIX shell would (`shlex.split`), so one string may
hold the whole command:

```python
@pyci.job
def lint(ctx):
    pyci.command("uv run ruff check .")
    pyci.command("uv run", "pytest", "-q")  # same as "uv run pytest -q"
```

Quotes keep an argument with spaces together: `pyci.command("git commit -m 'fix the bug'")` passes
`fix the bug` as one argument (a backslash escapes a quote). Nothing else of a shell happens: no pipes,
redirects, globbing or variable expansion. Note that the arguments are joined *before* splitting, so a quote
inside one argument pairs up with one in another. An unbalanced quote raises `ValueError`. The command runs in the run's shared checkout; a job with its own git workspace passes
`cwd=ctx.repo_path`. Under the runner, the working directory must lie inside the run's directory
(`<builds_dir>/<runner>/<commit>/`, also in `$PYCI_RUN_DIR`), else `ValueError`. This confines where the command
starts, not what it does: it is not a sandbox, and the command can still reach any path the runner's user can.

### Lifecycle hooks

Handlers subscribe to a run's lifecycle with `@pyci.on(HookType.JOB_STARTED)` or
`@pyci.on(HookType.JOB_FINISHED)`. A handler takes `(ctx, hook)`. `job_started` fires before the jobs run;
`job_finished` always fires, even after a failure, and carries `status` (`success` | `failed`) in `hook.payload`.
Handlers run in registration order, in the runner's process rather than in a job tree.

```python
import pyci
from pyci import Context, Hook, HookType


@pyci.on(HookType.JOB_STARTED)
def announce(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("Pipeline started at %s", ctx.commit)


@pyci.on(HookType.JOB_FINISHED)
def report(ctx: Context, hook: Hook) -> None:
    ctx.logger.info("Pipeline %s at %s", hook.payload.status, ctx.commit)
```

`hook.payload` is a `dict` whose keys also work as attributes (`hook.payload.status` and
`hook.payload["status"]` are the same); a missing key raises `AttributeError` / `KeyError`.
`job_started` has an empty payload; only `job_finished` carries `status`.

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
