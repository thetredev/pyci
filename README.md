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

### Executors and tags

A runner's `executor` decides how its jobs that declare an image run, and its `tags` say what it can run:

```toml
[[runners]]
name = "pyci"
url = "..."
branch = "main"
executor = "docker"          # "local" (default), "docker" or "podman"
tags = ["docker"]
docker_host = "unix:///var/run/docker.sock"  # optional, docker only: DOCKER_HOST for the docker program
volumes = ["/builds"]        # optional: mounted into every job container, see "Volumes" below
```

`pyci-runner register` takes the same as `--executor`, `--tag` and `--volume` (both repeatable) and `--docker-host`.

A job asks for tags and an image in `ci.py`:

```python
@pyci.job.image("alpine:3.25")
@pyci.job.tags("docker")
def x(ctx): ...
```

- **The pipeline always runs where the runner runs**: clone/fetch, workspaces, venvs, `ctx.data`, artifact downloads
  and uploads, hooks and every job without an image happen on the runner's host, whatever the executor.
- **A job with an image runs in a container that PyCI spawns** when the executor is `docker` or `podman`: after
  its workspace is prepared and its artifacts are downloaded, PyCI runs `docker run --rm ...` (or `podman run`)
  with that image, and uploads its artifacts once the container succeeded. The container's output goes to
  `job.log`; a non-zero exit fails the job. With the `local` executor a job with an image fails.
- **PyCI assumes** the `docker` / `podman` program is installed and on the runner's `PATH`, can be run by the
  runner's user, and, for docker, that the daemon socket is reachable; none of it is checked beforehand, a missing
  piece shows up as a failing job. For now PyCI only drives these two programs; there is no other container API.
- What the container gets: the run directory (`<builds_dir>/<runner>/<commit>/`: checkout, workspaces, `ctx.files`)
  mounted read-write at the same path, so every path in `ctx` is valid inside; the runner's own `pyci` mounted
  read-only at `/opt/pyci`; the runner's user (`--user uid:gid`, or `--userns=keep-id` with podman) and the job's
  `repo_path` as working directory. Nothing else is mounted, and the container never talks to the coordinator.
- The image must provide `python3` (3.15 or newer) and everything `ci.py` imports at module level, as no venv is
  made inside it. `ctx.data` is not passed into or out of a container: the job sees `None`, and what it sets is lost.
  Pass data on through `ctx.files` or artifacts.
- **Every job gets its own container, whatever its job tree**, and every job picks its image freely: jobs of one
  tree may use different images, or none (those run on the host). A job tree only decides what jobs can *share*
  (`ctx.files`, `ctx.data` for host jobs, and the volumes below).
- A runner only runs jobs whose tags it has **all** of (a job without tags runs anywhere). A lone runner, one
  without a coordinator, fails the run when a job needs tags it lacks.

#### Volumes

`volumes` is a list of `docker run --volume` / `podman run --volume` specs, mounted into every job container of the
runner. They are how the containers of one job tree share data without a shared host path (a remote Docker host,
a runner that itself runs in a container, a network file system). PyCI does not care what kind of volume it is;
it infers one thing from the spec, whether to keep it:

```toml
volumes = ["/builds"]                      # anonymous: no source. One temporary volume per job tree
volumes = ["my_nfs_volume:/builds"]        # named: persistent, mounted as given, never removed
volumes = ["/srv/builds:/builds:ro"]       # a bind mount (source is a path): persistent as well
```

- **Anonymous** (`/path`): PyCI creates one named volume per job tree and run (`pyci-<runner>-<commit>-<first job>-<n>`),
  mounts it in every container of that tree, and removes it when the tree is done. With docker it first runs
  `chown` (so the image needs one; busybox/alpine/debian have it) to hand the new volume to the runner's user,
  as docker creates volumes owned by root; rootless podman needs no such step.
- **Named or bind** (`source:/path[:options]`): passed through unchanged, kept after the run. Its contents are
  yours to clean up.
- **Where jobs find it**: the tree's own directory, `<path>/<runner>/<commit>/tree-<first job>`, as `ctx.tree_dir`
  (a `pathlib.Path`; the first job to need it creates it), inside the first volume in the list. This is the same
  layout as `builds_dir`, so a persistent volume can serve many runners, commits and trees. Jobs on the host
  (without an image) have `ctx.tree_dir = None`; use `ctx.files` there.
- **Only when the whole tree runs on this runner** (see below) anonymous volumes are created and `ctx.tree_dir` is
  set. A tree split over runners cannot share a volume; named and bind volumes are still mounted but `ctx.tree_dir`
  stays `None`, as nothing says other runners see the same data.

### Runner fleet

Several runners, on several servers, can take one pipeline apart by tags. They need a coordinator they all reach:

```sh
uv run pyci-runner coordinator --host 0.0.0.0 --port 8080 --data-dir coordinator-data
```

```toml
# server1/config.toml                       # server2/config.toml
coordinator = "http://coordinator:8080"     # coordinator = "http://coordinator:8080"
[[runners]]                                 # [[runners]]
name = "runner-01"                          # name = "runner-02"
tags = ["docker-01"]                        # tags = ["docker-02"]
```

(`coordinator` is a top-level key, next to `builds_dir`.)

Every runner polls the same repository and starts its own copy of each run. A job is run by exactly one of them:
when a job is ready, the runner asks the coordinator, which grants the first request from a runner that has the
job's tags. The other runners wait for the owner's outcome and go on from it: they start the jobs that need it,
or fail their run if it failed.

**Job trees stay on one runner where possible.** Along with a job, a runner tells the coordinator the tree it
belongs to and whether it has the tags of *every* job in that tree. The first runner that does becomes the tree's
owner and is given all of its jobs, even if another runner with the right tags asks for one first; the others wait.
If a runner that lacks some of the tree's tags claims a job first, the coordinator does not give up the tree yet:
it asks the fleet (see "Finding a runner for a tree" below). Only if no other runner can take it is the tree split
and its jobs go to whoever claims them. While the coordinator asks, other claims of that tree wait for the answer
(a runner that has all the tags just takes the tree instead). The owner of a tree runs its jobs one after the other
as `needs` allow.

#### Finding a runner for a tree

For this the coordinator needs to know which runners are there and to reach them. A `pyci-runner run` process that
has a `coordinator` and a `listen` address in its `config.toml` also *listens* and announces itself:

```toml
coordinator = "http://coordinator:8080"
listen = "0.0.0.0:9000"                  # where this process answers the coordinator
advertise = "http://server2:9000"        # how the coordinator reaches that address (default: http://<listen>)
```

- Every `[[runners]]` entry of the process is announced every 10 seconds with its tags and the repository and
  branch it watches (a hash of the URL without credentials, never the URL itself). The coordinator forgets a runner
  that misses three announcements, and a runner that is stopped says so.
- When a runner that lacks tags claims a job first, the coordinator sends an *offer* (`POST <advertise>/runners/<name>/offer`)
  to every active runner of the same repository and branch that has all the tags of the tree. The coordinator only
  carries the message: each runner's listener decides and answers at once, independently of its `check_interval`.
- A runner accepts if it has the tags and a free slot (`concurrent` counts runs, and slots promised to an offer
  count too). It then wakes its poller, so its run of that commit starts now, and keeps the slot for 60 seconds
  until that run starts. The first runner to accept owns the tree; the others that accepted are told to let go of
  their slot.
- A process without `listen` is never asked: it can still claim jobs, but cannot be offered a tree. If the coordinator
  is not reachable from `advertise` (or the other way round), the runner simply is not found and the tree is split.
- **Both directions are plain HTTP without authentication.** The coordinator POSTs to the address a runner announces,
  and anyone who can reach the listener can offer it a tree (which only makes it start a run it would start anyway).
  Keep both on a network you trust. A job nobody has the tags for makes every waiting run fail once any runner's run
has failed; a run that waits longer than an hour for a job gives up.

Jobs that run on different runners share nothing but artifacts: `ctx.files` and `ctx.data` are per job tree and
per runner. A job publishes files, a later job on any runner fetches them:

```python
@pyci.job.tags("docker-01").artifacts({"abc.zip": ["abc.txt"]})
def x(ctx):
    with ctx.files.open("abc.txt", "w") as f:
        f.write("test")


@pyci.job.needs(x).artifacts({"abc.zip": ["abc.txt"]}).tags("docker-02")
def y(ctx):
    with ctx.files.open("abc.txt", "r") as f:
        ctx.logger.info(f.read())  # "test"
```

- `.artifacts({zip name: [files in ctx.files]})` on a job uploads those files as one zip once the job succeeded.
  On `needs(...)` it downloads them into `ctx.files` before the job starts. **If one runner runs the whole job
  tree (see above) nothing is uploaded or downloaded**: the tree's jobs share `ctx.files` anyway, so the files stay
  where they are, and no coordinator is needed (a lone runner supports artifacts for that reason). The zip name must be published by
  exactly one of the needed jobs (`pyci.DependencyError` otherwise) and `failed(...)` needs cannot download. A
  tree split over runners needs a coordinator for them; without one, its jobs fail.
- Zips are stored, not compressed (`zip -0`). The coordinator keeps them like the runners keep `builds_dir`, plus a
  metadata file: `<data-dir>/<runner>/<commit>/files/tree-<first job>/<name>.zip` and `<name>.zip.json` (the files,
  their sizes, the zip's size and its sha256).
- The coordinator is a plain HTTP server: `PUT`/`GET /artifacts/<runner>/<commit>/files/<tree>/<name>` for zips and
  their metadata, and JSON endpoints for claims and job outcomes. **It has no authentication and keeps claims in
  memory**: it binds `127.0.0.1` unless told otherwise, so only expose it on a network you trust, and restart it
  only between runs.

## End-to-End Tests

Two images, both built from the repository root (`e2e/` holds the second one and the compose stack):

| Image | Build | Contains |
|---|---|---|
| `pyci` | `docker build -t pyci .` (`Dockerfile`) | PyCI itself. The default command is the fleet coordinator on port 8080, with its artifacts in the volume `/data`. |
| `pyci-runner` | `docker build -f e2e/Dockerfile -t pyci-runner .` | PyCI plus everything its jobs need: Python 3.15, `uv`, `git` and the `docker` client (for jobs that declare an image; mount the engine's socket for those). Runs as user `pyci`, its runs live in the volume `/var/lib/pyci/builds`. |

The git version normally comes from tags; there is no `.git` in the images, so pass `--build-arg PYCI_VERSION=1.2.3`
if you care.

The runner image has no `config.toml`: its entrypoint writes one from environment variables (`e2e/render_config.py`),
so the repository and the fleet are chosen when you start it, not when you build it:

| Variable | Meaning | Default |
|---|---|---|
| `PYCI_REPO_URL` | the git repository to watch (credentials may be part of the URL) | **required** |
| `PYCI_REPO_BRANCH` | its branch | `main` |
| `PYCI_COORDINATOR_URL` | the coordinator, e.g. `http://pyci:8080`; with it the runner also listens for offers | none (a lone runner) |
| `PYCI_CHECK_INTERVAL` / `PYCI_CONCURRENT` | seconds between polls / runs at once | `3` / `1` |
| `PYCI_BUILDS_DIR` | where runs live | `/var/lib/pyci/builds` |
| `PYCI_LISTEN` / `RUNNER_ADVERTISE` | the listener, and how the coordinator reaches it | `0.0.0.0:9000` / `http://<RUNNER_NAME>:<port>` |
| `RUNNER_NAME` / `RUNNER_TAGS` | the runner's name / comma separated tags | the host name / none |
| `RUNNER_EXECUTOR` / `RUNNER_VOLUMES` / `RUNNER_DOCKER_HOST` | `local`, `docker` or `podman` / volume specs / `DOCKER_HOST` | `local` / none / unset |

`e2e/compose.yaml` is a small fleet: the coordinator (`pyci`), a git server (`repo`, serving the test pipeline) and
three runners with different tags. All runners share `e2e/runner.env` (`env_file`), which names the repository, so
pointing the fleet at your own repository is one edit there; the runners' own name and tags are set on the services.

```sh
docker compose -f e2e/compose.yaml up --build     # the whole stack
docker compose -f e2e/compose.yaml up --build pyci runner-01 runner-02   # your repository, your runners
```

**Jobs with an image from inside a runner container.** The runner image has the `docker` client; mount the engine's
socket into it (`/var/run/docker.sock`, or for rootless podman `$XDG_RUNTIME_DIR/podman/podman.sock`) and set
`RUNNER_EXECUTOR=docker` (podman's socket speaks the same API). The engine then runs the job containers *on the host*
and resolves the paths of `--volume` there, so three things have to be arranged, as `e2e/compose.yaml` does:
the builds directory is mounted at the same path in the runner and on the host (`PYCI_BUILDS_DIR`); `PYCI_CONTAINER_PYCI_DIR`
names a copy of the runner's `pyci` package on that shared directory (the entrypoint makes the copy), because the package
inside the image does not exist on the host; and the runner needs the right to use the socket (root in its container,
which is the socket's owner with rootless podman). `PYCI_CONTAINER_OPTIONS` adds arguments (one per line) to every
`docker run`, e.g. `--security-opt` / `label=disable` on SELinux hosts. Both variables are read from the runner's
environment; the E2E tests cover all of this.

The coordinator also answers `GET /runners` with the runners that announced themselves (name, URL, tags).

The tests in `tests/e2e` bring that stack up (`docker compose`, which works with docker and, through its socket,
podman), push commits to the git server and check from the outside which runner ran which job and whether the files
went through the coordinator. Besides the test pipeline they push others (`tests/e2e/pipelines/`: hooks, git
workspaces, conditional needs, failing and broken runs), run a lone runner without a coordinator, restart the git server,
the coordinator and a runner, and send malformed requests to the coordinator and a runner's listener. They build
images, so the normal run leaves them out (they carry the `e2e` marker, which the default run deselects, see
`conftest.py`):

```sh
uv run pytest --e2e-only      # only the E2E tests; PYCI_E2E_KEEP=1 leaves the stack running; starts podman.socket itself if it is not active (and stops it again)
# the engine socket for job containers: rootless podman's if it exists, else docker's ($DOCKER_HOST, /var/run/docker.sock);
# with neither, the run stops with exit status 1 and a message
uv run pytest --e2e           # unit tests and E2E tests
```

The coverage report of an E2E run is the coverage of the stack: `e2e/compose.coverage.yaml` (added only by the tests,
while pytest-cov measures) starts `coverage` in every Python process of the containers (coordinator, runners, their
worker processes and the job containers) through a `sitecustomize.py` on `PYTHONPATH`, and the tests combine that data
with their own once the stack is down.

## Development

```sh
uv sync
uv run pytest          # includes coverage
uv run ruff check . && uv run ruff format --check .
uv run ty check
```
