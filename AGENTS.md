# AGENTS.md

Guidance for AI coding agents working in this repository. Keep this file up to date (see "Mandatory rules").

## Project overview

`pyci` is a CI/CD system powered by native Python: a runner that watches git repositories and runs jobs, and a small framework (`pyci`) that the user's pipeline is written against. A repository's pipeline is a `ci.py` at its root that declares jobs with `@pyci.job` with `@pyci.job.needs(...)` / `@pyci.needs(...)` and may subscribe to lifecycle hooks with `@pyci.on(HookType.X)`. The runner and the user's pipeline are both applications built on the same `pyci` framework.

- **`pyci-runner register --name N --url URL [--branch main] [--executor local]`** adds a `[[runners]]` entry to `config.toml`.
- **`pyci-runner run`** polls every registered branch and starts a job for each new commit.
- **`pyci-runner coordinator [--host --port --data-dir]`** serves the fleet coordinator (claims, outcomes, artifact zips).
- A run fires `job_started`, then the jobs in dependency order, then `job_finished` (always fires, payload `status` = `success` | `failed`). Independent jobs run in parallel threads; after the first failing job no new job starts, running ones finish, and the run fails. There are no fixed stages (build/test/publish); ordering comes only from `needs`.
- This repository's own `ci.py` is PyCI's pipeline (a `lint` job and a `test` job that needs it), written as user code.

## Mandatory rules

- **Tests are required.** Every function or member implementation and every behavioral change must come with `pytest` test case(s). A change is not done until its tests exist and pass.
- **The Docker E2E suite is opt-in.** `tests/e2e` needs a container engine, builds images and takes minutes, so `conftest.py` (repo root) marks everything under it `e2e` and a normal `pytest` run leaves it out. `--e2e` runs it in addition to the unit tests, `--e2e-only` runs only it (reports as usual, without the coverage gate); `-m e2e` still works. While pytest-cov measures, the containers do too: `tests/e2e/conftest.py` fills a shared directory (`stack.prepare_coverage`: the host's `coverage` package, a `sitecustomize.py`, a coveragerc), adds `e2e/compose.coverage.yaml` (`PYTHONPATH`/`COVERAGE_PROCESS_START` for every service, mounts for the job containers via `PYCI_CONTAINER_OPTIONS`) and after `compose down` copies the data next to pytest-cov's (`stack.collect_coverage`), which combines it (`[tool.coverage.paths]` maps the image paths to `src/pyci`). The E2E run's report is therefore the stack's coverage (about 94%; what is left is input validation, races and network failures, which the unit tests cover). A new runner/coordinator feature gets an E2E scenario too. The engine socket mounted into the runners is chosen by `stack.engine_socket()`: rootless podman's, else docker's (`$DOCKER_HOST` unix socket, `/var/run/docker.sock`); none makes the session `pytest.exit` with status 1. Run `timeout 900 uv run pytest --e2e-only`, which starts rootless podman's `podman.socket` itself when it is not active and stops it afterwards (docker hosts: nothing happens) when `e2e/`, the Dockerfiles, `compose.yaml` or the runner/coordinator protocol change. Keep `e2e/render_config.py` covered by `tests/test_docker_config.py` (no engine needed). Update `e2e/` and `README.md` ("Docker") when `config.toml` keys, `pyci-runner` commands or environment variables change.
- **Test runs are under a timeout.** Every `pytest` run an agent starts is wrapped in `timeout 300` (for example `timeout 300 uv run pytest -q --no-cov`), so a hang is stopped and reported. A run that hits the timeout is a failure to investigate, not to re-run with a longer limit.
- **Coverage must stay at or above 80%** (total). The gate in `pyproject.toml` (`[tool.coverage.report] fail_under`) is **98** so that a drop is noticed; do not leave a new branch untested.
- **Lint, format and types must pass**: `uv run ruff check .`, `uv run ruff format --check .`, `uv run ty check`.
- **Use `uv`** for all dependency and Python management. Do not use bare `pip`, `python -m venv` or `poetry`.
- **Use `.venv`** as the only working Python environment. Do not create other virtualenvs in the repo. `requires-python` is `>=3.15` (`.python-version`: 3.15).
- **Document user-visible changes** in `README.md` (the `ci.py` API, hooks, `config.toml` keys, runner commands).
- **Keep this file up to date.** Any change that makes a statement here untrue, or adds something a future agent must know (modules, data flow, invariants, commands, tooling, test helpers, coverage rules), updates `AGENTS.md` in the same change. Never describe planned behaviour as existing.

## Environment setup

```bash
uv sync                                   # creates .venv and installs project + dev dependencies
```

```bash
uv run pytest                             # includes coverage (terminal, HTML/XML/JUnit under coverage/); gate is fail_under
timeout 300 uv run pytest -q --no-cov -x  # quick run while iterating, then a full run with coverage before finishing
uv run ruff check .                       # lint (rules: E,F,I,UP,B,SIM,RUF)
uv run ruff format .                      # format (line length 120)
uv run ty check                           # types of src/ and tests/
```

Runtime dependencies: none (standard library only; keep it that way unless there is a strong reason). Dev tools: `uv add --dev <pkg>`. Commit `pyproject.toml` and `uv.lock` together.

## Architecture

```
src/pyci/
  __init__.py     public API: Context, Hook, HookType, GitStrategy, SubmoduleStrategy, Handler, Registry, DependencyError, default_registry, on, job, needs, git, failed, succeeded, command
  git_settings.py GitStrategy/SubmoduleStrategy (StrEnums), GitSettings (as declared) / ResolvedGitSettings, GitConfig (`pyci.git`) + SubmoduleConfig; validation of depth/constants
  files.py        FileStore: `ctx.files.open` (default mode a+ with seek(0)) / `path`; names must stay inside the root
  artifacts.py    ArtifactUpload/ArtifactDownload, the ArtifactTransport Protocol, `pack`/`unpack` (uncompressed zips, `ZIP_STORED`), `publish`/`fetch` (upload after a job, download before it)
  dispatch.py     Dispatcher Protocol (`claim`/`wait`/`report`), StandaloneDispatcher (tag check for a lone runner), NoRunnerError, RemoteJobError
  dependency.py   `failed(x)` / `succeeded(x)` -> Dependency(job, NeedState): conditional `needs` entries (a plain need is not a Dependency)
  constants.py    every named constant (file/dir names, env vars, defaults, logger names, git/uv program names, CLI/config keys), prefixed by context (`FILES_`, `RUN_`, `VENV_`, `WORKER_`, `CONFIG_`, `CLI_`, `LOGGER_`, ...). Values only, imports nothing from PyCI
  hooks.py        HookType (StrEnum of lifecycle hook hooks), Payload (dict with attribute access, read-only attrs), Hook (frozen dataclass: type, payload)
  command.py        `pyci.command(*args, cwd=None)`: joins args with spaces, `shlex.split`s the result (quotes group words), `subprocess.run(check=True)`; the resolved cwd must be inside `$PYCI_RUN_DIR` (set by the worker via `_venv_environment`), else ValueError
  context.py      Context handed to every handler/job: repo_path, commit, variables, logger, data (free-form, shared by all jobs of a run; unsynchronised)
  registry.py     Registry: `on` (lifecycle hooks), `job` / `job()` / `job.needs(...)` (JobDecorator) and `needs(...)` (stashes needs on the function, also updates an already registered job) + jobs_in_order (validation, sequential order; DependencyError on unknown/cycle) / run_jobs (thread pool, optional `prepare` for git workspaces, a job starts when its `needs` are done, logs `Job X started/finished`), dispatch; module-level default_registry / on / job / needs
  runner/
    cli.py        `pyci-runner` entry point (register, run); wires config -> Poller -> executor
    config.py     config.toml (GitLab Runner layout): Config, RunnerConfig, load_config, register_runner
    git.py        remote_head(url, branch): `git ls-remote` wrapper
    coordinator.py  CoordinatorState (in-memory claims/outcomes) + `make_server` (stdlib ThreadingHTTPServer: claims, status, run failure, `PUT`/`GET` artifact zips and `.json` metadata under `<data dir>/<runner>/<commit>/files/<tree>/`); no authentication
    coordination.py CoordinatorClient (Dispatcher + ArtifactTransport over HTTP), `coordination_from_environment(environ, commit)` -> (dispatcher, transport)
    container.py  `ContainerJobs(program, runner, repo_path, commit, run_dir, volumes)` -> the `containers` argument of `run_jobs`: one `<docker|podman> run --rm ...` per job with an image (command in `container_command`); the container runs the worker's `--container-job` mode; `parse_volume`, per-tree anonymous volumes (`pyci-<runner>-<commit>-<tree>-<n>`, chown'd for docker, removed by `cleanup`), `ctx.tree_dir` = `<target>/<runner>/<commit>/tree-<first job>`
    members.py    `Members`: the coordinator's registry of active runners (`announce` / `leave` / TTL) and `ask(commit, tree, tree_tags, repo, requester)`, which POSTs offers to the runners' listeners in parallel (first accept wins, the other acceptors get `release`); the `Negotiator` Protocol `CoordinatorState` depends on
    presence.py   runner side: `repo_key` (hash of url without credentials + branch), `Availability` (`concurrent` slots, promises per commit with a TTL), `Responder` + `make_listener` (`POST /runners/<name>/offer|release`), `Presence` (listener thread + announcements; only used when `coordinator` and `listen` are configured)
    poller.py     Poller: polls runners, submits a Job per new commit to a ThreadPoolExecutor(concurrent)
    executors/
      base.py     Executor Protocol, JobResult(success, log_path, skipped, reason)
      local.py    LocalExecutor (also what `docker` / `podman` map to in `EXECUTORS`; the executor name travels in `PYCI_EXECUTOR`): clone/fetch/checkout into builds_dir/<runner>/<commit>/repo, run the worker, log to job.log
    lock.py       try_commit_lock(run_dir): non-blocking exclusive flock context manager yielding whether it was acquired
    venv.py       ensure_venv (uv sync / uv venv per tree, then `uv pip install -r requirements.txt` if the repo root has one), pyci_path_shim (symlink dir for PYTHONPATH), python_path
    workspace.py  prepare_workspace(workspace, settings, url, commit): GIT_STRATEGY/depth/submodule semantics via the git CLI; origin_url
    worker.py     `python -m pyci.runner.worker <repo_path> <commit> [<run_dir>]`: `bootstrap` makes the `venvs/run` venv and re-runs itself there with `--supervised` (so ci.py may import project dependencies at module level; the runner's Python must never import ci.py); the supervisor imports ci.py, fires `job_started`, runs every job tree in its own venv + subprocess (`--jobs a,b` is that subprocess: `run_jobs(only=)`; git-setting jobs get a workspace via `prepare_workspace`), fires `job_finished`
Dockerfile        the `pyci` image (default command: the coordinator); `.dockerignore` keeps the build context to the sources
e2e/              runner image (`Dockerfile`, `docker-entrypoint.sh`, `render_config.py`: config.toml from `PYCI_*` / `RUNNER_*` environment variables), `compose.yaml` (coordinator `pyci`, git server `repo`, runners 01-03 with `env_file: runner.env`), `compose.coverage.yaml` (coverage override, see "Mandatory rules"), `tests/e2e/` (pytest suite that drives the compose stack: `stack.py` helpers (`push_commit(files)` / `push_pipeline(name)` push a commit with exactly those files, `outcome(runner, commit)` reads a run's end from the runner's log), `conftest.py` session fixture, `repo/` = the git server image and the test pipeline, `pipelines/` = other pipelines pushed as `ci.py` by single tests; `test_fleet.py`, `test_pipelines.py`, `test_endpoints.py`; `tests/test_e2e_stack.py` covers the helpers without an engine)
ci.py             this project's own pipeline (user code on top of the framework)
versioning.py     hatchling metadata hook: version from git tags via setuptools-scm
tests/            mirrors src/ (tests/runner/ for the runner); `tests` and `tests/runner` are packages so helpers import as `from tests.runner.fleet import ...` (`fleet.py`: real coordinator on a loopback port; `conftest.py`: `coordinator` fixture)
```

Data flow: `Poller.poll_once` -> `Job(runner, commit)` -> `LocalExecutor.run` (clone, `git checkout --force <commit>`) -> subprocess `pyci.runner.worker` with `cwd=repo_path` -> `load_pipeline` imports `ci.py` (its `@job`/`@on` registrations land on `default_registry`) -> `run_job` dispatches `job_started`, runs the jobs, and always dispatches `job_finished`.

## Invariants: do not break these

- **Paths handed to the worker are absolute.** The worker runs with `cwd=repo_path`, so a relative `repo_path` (`builds_dir` is relative by default) would be resolved twice and `ci.py` would not be found. `LocalExecutor.run` resolves it.
- **`job_finished` always fires**, with `status` in its payload, even when loading `ci.py` or an earlier job failed. After the first failing job no further job starts.
- **Conditional needs**: a job with a `failed(x)` need (a handler) runs only if `x` failed, is skipped if `x` succeeded or was skipped, may start after a failure elsewhere, and its own failure does not fail the run (a failure of any other job does). A job explicitly needed via `failed(x)` or `succeeded(x)` is tolerated the same way (`Registry._tolerated_failures`); a plain `needs(x)` anywhere on `x` overrides that, so `x` failing fails the run. Resolution is `Registry._settle`; `needs` of all kinds still form trees and cycles.
- **A job never starts before all its `needs` finished**, and no job starts after a failure (jobs run in parallel threads, so they must be thread-safe); hook handlers run in registration order, and `Registry.dispatch` returns how many ran.
- **The runner and the user's pipeline share one installation of `pyci`** (the worker runs in the runner's venv via `sys.executable`), so `default_registry` is the same object for both.
- **A failing poll or job never kills the runner**: `Poller` logs and continues; one runner's failure does not affect the others.
- **`pyci` (framework) must not import from `pyci.runner`.** User pipelines depend on the framework only.
- **The job log is the job's output**: every subprocess of a job writes stdout and stderr to `job.log`, and every preparation step (clone/fetch/checkout, venv creation, `uv sync`, package installs) logs an `INFO` line there first. Log descriptions, never command lines: runner URLs may carry credentials.

- **A run is keyed by its commit**: `builds_dir/<runner>/<commit>/` holds `repo/`, `job.log`, `workspaces/<job>`, `venvs/run`, `venvs/tree-<first job>` and `files/tree-<first job>`; nothing is shared between commits. The one shared case, same runner + same commit, is excluded by `runner/lock.py` (`try_commit_lock`, a non-blocking `flock` on `<commit>/run.lock` held by `LocalExecutor.run` for the whole run): the second run is skipped (`JobResult(skipped=True, reason=...)`, logged by the CLI callback) and must not touch the directory, in particular not open/truncate `job.log`. Executors pass that directory (`run_dir`) to the worker.
- **Jobs connected by `needs` form a tree** (`Registry.job_trees`); each tree runs in its own process and venv, trees run in parallel, `ctx.data` is shared only inside a tree, a failing tree does not stop the others but fails the run. The tree process gets the runner's `pyci` via PYTHONPATH (a symlink dir containing only `pyci`), never an installed copy. `ci.py` is imported only inside project venvs (run venv + tree venvs), never by the runner's own Python.
- **Tree affinity**: `Dispatcher.claim(job, tags, tree, tree_tags)` also names the job's tree (its first job) and all its tree's tags; `CoordinatorState.claim` gives a whole tree to the first runner that has `tree_tags` (`TreeRecord.owner`), unless a runner lacking some tags took a job first (`split`). If the first claimer lacks tags, `CoordinatorState.claim` runs the search outside its lock (`TreeRecord.negotiating` is an Event: other non-covering claims of the tree wait for it, a covering claim takes the tree, a release goes to an acceptor that lost); no negotiator or no taker means `split`. `Dispatcher.owns_tree(tree)` is then True and `_run_job` neither uploads nor downloads artifacts (the tree shares its file store); a `StandaloneDispatcher` owns every tree, so a lone runner needs no coordinator for artifacts. Anonymous volumes and `ctx.tree_dir` exist only for locally owned trees. Containers are one per job, regardless of tree; images are per job.
- **Tags and the fleet**: a job's tags (`@pyci.job.tags`) must all be among its runner's tags. Every runner runs its own copy of a run; per job, at ready time, `Dispatcher.claim` decides (the coordinator grants the first claim from a runner with the tags), non-owners `wait` for the owner's reported outcome (failed -> `RemoteJobError`, never ran -> dependents skipped), the owner `report`s. After a failed run the supervisor calls `fail_run` so waiters for unclaimed jobs give up. Without a coordinator `StandaloneDispatcher` raises `NoRunnerError` for missing tags. Executors pass `PYCI_RUNNER`, `PYCI_RUNNER_TAGS`, `PYCI_COORDINATOR`, `PYCI_EXECUTOR`, `PYCI_VOLUMES` (one spec per line), `PYCI_REPO` (repo key), `DOCKER_HOST`; a job container gets `PYCI_TREE_DIR` to every worker process; `LocalExecutor(builds_dir, coordinator=None)` is the Executor constructor.
- **Artifacts** are the only channel between runners (`ctx.files`/`ctx.data` are per tree per runner): uploaded after the job's function succeeded, downloaded before it starts, always uncompressed zips (`zip -0`) plus a `.json` metadata file. `Registry.run_jobs` validates artifact plans upfront (a download needs exactly one needed job that publishes the zip; none without a coordinator). The coordinator validates names (`COORDINATOR_NAME_PATTERN`) and zips, and has no authentication: keep it bound to localhost by default.
- **The pipeline runs locally; only jobs with an image run in a container.** Trees, venvs, workspaces, `ctx.data`, artifacts and hooks are always on the runner's host. In `_run_job` (registry) a job with an image calls `containers(context, name, image)` instead of its function, after workspace preparation and artifact downloads and before uploads; the worker passes `container_runner(...)` only if `PYCI_EXECUTOR` is `docker` or `podman` (else the job fails). The container runs `python3 -m pyci.runner.worker --container-job NAME --job-repo ... --files ...` on the run directory mounted at the same path with `pyci` read-only at `/opt/pyci`, without the coordinator variables; `ctx.data` does not cross into it. `PYCI_CONTAINER_PYCI_DIR` (where the engine finds the `pyci` package; default: this process's own) and `PYCI_CONTAINER_OPTIONS` (extra `run` arguments, one per line) adapt the command to a runner that talks to its host's engine through a mounted socket (`e2e/compose.yaml`: builds dir at the same path on both sides, the entrypoint copies `pyci` there). PyCI assumes the `docker`/`podman` binary (and docker's socket) exists and does not check. Tests use a stand-in program on PATH (`tests/runner/test_container.py`), not a real container runtime.
- **`pyci.command` stays in the run directory**: every worker process gets `PYCI_RUN_DIR=<builds_dir>/<runner>/<commit>`; `command` refuses a (symlink/`..` resolved) cwd outside it. It does not sandbox the command itself. Without the variable (outside the runner) nothing is checked.
- **Files are per tree**: `Context.file_store` is a `FileStore` at `<run_dir>/files/tree-<first job>` (hooks: `files/hooks`), created empty by the tree/run process at start (`_fresh_file_store`); `for_job` keeps it, so git-workspace jobs share it. `Context(...)` without a store raises on `ctx.files`.
- **Git settings are per job, resolved as job over pipeline-wide (`pyci.git`) over GitLab defaults.** A job with any setting runs in `<builds_dir>/<runner>/<commit>/workspaces/<job>` (`Context.for_job`: new `repo_path`, shared `data`/`variables`/`logger`); the shared checkout only exists to load `ci.py`. The framework stores settings, the runner (`runner/workspace.py`) acts on them: `Registry.run_jobs(..., prepare=)` is the seam.

## Python conventions

Follow the existing code when it differs from these defaults.

- Named constants live only in `src/pyci/constants.py`, with a prefix for their context (`RUN_LOG_FILE`, `CONFIG_DEFAULT_BRANCH`). Add new ones there, not in the module that uses them. Enums and the `EXECUTORS` registry stay with their code.
- Modern syntax for Python 3.15 (`X | None`, `type` aliases, `StrEnum`, `slots=True` dataclasses).
- Type hints on all public functions, methods and members. Extension points are `Protocol`s (`Executor`); test fakes satisfy them structurally. `ty check` must pass.
- Keep modules small and focused. Pass settings as values (`Config`, `RunnerConfig`, `Job`), not `argparse.Namespace`; keep logic importable so it is testable without invoking the CLI.
- `snake_case` for functions and variables, `PascalCase` for classes, `UPPER_SNAKE_CASE` for constants.
- Handle errors explicitly: raise specific exceptions with actionable messages; do not swallow exceptions silently (the runner's top-level handlers log with `logger.exception`).
- No mutable default arguments or global mutable state beyond `default_registry`.
- Imports at module top level; no `import *`. Line length is 120; run `uv run ruff format` rather than reformatting by hand.

## Testing conventions

- Tests live under `tests/`, named `test_*.py`, and follow the module they cover (`tests/runner/test_poller.py` for `runner/poller.py`, `test_worker_executor.py` for the worker and executors, ...).
- Tests run without network access or a real git server (the Docker E2E suite is the one exception). Use a local bare repository under `tmp_path` or inject fakes (`Poller` takes a `resolve_head` callable; executors take a `builds_dir`). Never clone the URLs of a real `config.toml`.
- Use `tmp_path` and `monkeypatch` for filesystem and environment interaction.
- Cover success and failure paths (missing `ci.py`, failing handler, failing checkout, `job_finished` after a failure).
- Keep tests deterministic: no wall-clock sleeps (wait on `threading.Event` or call `poll_once` directly), no unseeded randomness, no reliance on test order.
- Regression tests for path handling use a relative `builds_dir`.
- The constants rule applies to tests too: a value that `src/pyci/constants.py` defines (directory and file names, env vars, statuses, logger names, program names, defaults) is imported from there, not written as a literal. Test-only values (fixture sources, arbitrary `tmp_path` names, test data) stay inline. Add a new shared value to `constants.py` rather than defining it in a test module.

## Repository hygiene

- **Never commit, amend, tag or push yourself.** Leave changes in the working tree for the user to review. Do not stage files either, unless the user explicitly asks for that action.
- Do not commit `.venv/`, caches (`__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.coverage`), `coverage/` or `dist/`. Also keep `builds/` (job checkouts and logs) and the local `config.toml` (it holds the user's repository URLs) out of commits.
- Never commit credentials, tokens or private hostnames. Runner URLs with embedded credentials do not belong in the repository.
- `/testing`, `/OUTLINE.md` and `/public` are git-ignored personal or generated paths: do not touch them.
- Keep changes minimal and scoped to the task; do not reformat unrelated files.
- Before reporting a task complete, run the full suite with coverage (`timeout 300 uv run pytest`) and the three lint commands, and report the actual results, including failures.
