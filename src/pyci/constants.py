"""Every named constant of PyCI, grouped by context and prefixed with it (`FILES_`, `RUN_`, `CONFIG_`, ...).

Values only: this module imports nothing from PyCI, so the framework and the runner can both use it.
Enums (`GitStrategy`, `HookType`, `NeedState`, ...) and the `EXECUTORS` registry live with their code.
"""

from pathlib import Path

# Logging
LOGGER_FRAMEWORK = "pyci"  # the framework's logger, also the default `ctx.logger`
LOGGER_RUNNER = "pyci.runner"  # the runner's own logger

# Files: `ctx.files` (see pyci.files)
FILES_DEFAULT_MODE = "a+"  # creates, appends on write, reads from the start
FILES_DEFAULT_ENCODING = "utf-8"  # text files unless an encoding is given

# Command: `pyci.command` (see pyci.command)
COMMAND_RUN_DIR_ENV = "PYCI_RUN_DIR"  # set by the worker; the run directory command() must stay inside

# Registry: thread pool of run_jobs (see pyci.registry)
REGISTRY_MAX_THREADS = 32  # upper bound of the job thread pool
REGISTRY_EXTRA_THREADS = 4  # the pool size is min(REGISTRY_MAX_THREADS, CPUs + REGISTRY_EXTRA_THREADS)

# Run: outcomes reported to hooks and logs
RUN_STATUS_SUCCESS = "success"
RUN_STATUS_FAILED = "failed"

# Run directory layout: `<builds_dir>/<runner>/<commit>/` (see runner/executors/local.py and runner/worker.py)
RUN_LOG_FILE = "job.log"
RUN_REPO_DIR = "repo"  # the shared checkout that ci.py is loaded from
RUN_WORKSPACES_DIR = "workspaces"  # one workspace per job with git settings
RUN_VENVS_DIR = "venvs"
RUN_FILES_DIR = "files"
RUN_HOOKS_STORE = "hooks"  # `files/hooks`: the store of the job_started/job_finished hooks
RUN_TREE_PREFIX = "tree-"  # tree directories are named `tree-<first job>`
RUN_VENV = "run"  # the venv of the supervising process (`venvs/run`)

# Lock: one run per runner and commit (see runner/lock.py)
LOCK_FILE = "run.lock"

# Virtual environments (see runner/venv.py)
VENV_SHIM_DIRECTORY = "pyci-path"  # PYTHONPATH directory that holds only the shim link
VENV_SHIM_LINK = "pyci"  # the link to the runner's pyci package inside the shim directory
VENV_REQUIREMENTS_FILE = "requirements.txt"  # installed next to ci.py, when present
VENV_PROJECT_FILE = "pyproject.toml"  # its presence selects `uv sync` over `uv venv`
VENV_BIN_DIR_POSIX = "bin"
VENV_BIN_DIR_WINDOWS = "Scripts"
VENV_PYTHON_NAME = "python"

# Worker: the user's pipeline and the worker process (see runner/worker.py)
WORKER_MODULE = "pyci.runner.worker"  # `python -m` target of the worker
WORKER_PIPELINE_FILE = "ci.py"
WORKER_PIPELINE_MODULE = "user_ci"  # module name ci.py is imported as
WORKER_FLAG_JOBS = "--jobs"  # internal: run one job tree in this process
WORKER_FLAG_SUPERVISED = "--supervised"  # internal: already inside the run venv
WORKER_LOG_FORMAT = "%(levelname)s %(message)s"

# Environment variables set for processes the runner starts
ENV_PYTHONPATH = "PYTHONPATH"
ENV_VIRTUAL_ENV = "VIRTUAL_ENV"  # removed, so an outer venv does not leak into a project venv
ENV_UV_PROJECT_ENVIRONMENT = "UV_PROJECT_ENVIRONMENT"  # where `uv sync` puts the project venv

# Git and uv: programs and the names git uses
GIT_EXECUTABLE = "git"
GIT_DIR_NAME = ".git"  # a workspace is a git repository once this exists
GIT_REMOTE_ORIGIN = "origin"
GIT_FETCH_HEAD = "FETCH_HEAD"
GIT_HEADS_REF_PREFIX = "refs/heads/"
UV_EXECUTABLE = "uv"

# Executors (see runner/executors)
EXECUTOR_LOCAL = "local"

# Runner configuration: config.toml (see runner/config.py)
CONFIG_DEFAULT_PATH = Path("config.toml")
CONFIG_DEFAULT_CONCURRENT = 1
CONFIG_DEFAULT_CHECK_INTERVAL = 3.0  # seconds between polls
CONFIG_DEFAULT_BUILDS_DIR = Path("builds")
CONFIG_DEFAULT_BRANCH = "main"
CONFIG_DEFAULT_EXECUTOR = EXECUTOR_LOCAL
CONFIG_KEY_CONCURRENT = "concurrent"
CONFIG_KEY_CHECK_INTERVAL = "check_interval"
CONFIG_KEY_BUILDS_DIR = "builds_dir"
CONFIG_KEY_RUNNERS = "runners"
CONFIG_KEY_NAME = "name"
CONFIG_KEY_URL = "url"
CONFIG_KEY_BRANCH = "branch"
CONFIG_KEY_EXECUTOR = "executor"
CONFIG_RUNNER_TABLE = "[[runners]]"

# Command line: `pyci-runner` (see runner/cli.py)
CLI_PROG = "pyci-runner"
CLI_COMMAND_REGISTER = "register"
CLI_COMMAND_RUN = "run"
CLI_LOG_FORMAT = "%(asctime)s %(name)s %(message)s"
