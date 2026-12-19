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
WORKER_FLAG_CONTAINER_JOB = "--container-job"  # internal: run this one job (inside its container)
WORKER_FLAG_JOB_REPO = "--job-repo"  # internal: the job's `ctx.repo_path` (a workspace or the checkout)
WORKER_FLAG_FILES = "--files"  # internal: the job's `ctx.files` directory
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
EXECUTOR_DOCKER = "docker"
EXECUTOR_PODMAN = "podman"
CONTAINER_EXECUTORS = (EXECUTOR_DOCKER, EXECUTOR_PODMAN)  # the executor is also the program that is run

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
CONFIG_KEY_TAGS = "tags"
CONFIG_KEY_VOLUMES = "volumes"  # volumes mounted into every job container, see runner/container.py
CONFIG_KEY_DOCKER_HOST = "docker_host"  # DOCKER_HOST of the docker program (docker executor only)
CONFIG_KEY_COORDINATOR = "coordinator"  # URL of the fleet coordinator
CONFIG_KEY_LISTEN = "listen"  # `host:port` this runner process answers the coordinator on
CONFIG_KEY_ADVERTISE = "advertise"  # the URL the coordinator reaches that listener at
CONFIG_RUNNER_TABLE = "[[runners]]"

# Command line: `pyci-runner` (see runner/cli.py)
CLI_PROG = "pyci-runner"
CLI_COMMAND_REGISTER = "register"
CLI_COMMAND_RUN = "run"
CLI_COMMAND_COORDINATOR = "coordinator"
CLI_LOG_FORMAT = "%(asctime)s %(name)s %(message)s"

# Artifacts: zip files that jobs publish and download through the coordinator (see pyci.artifacts)
ARTIFACT_SUFFIX_METADATA = ".json"  # the metadata of `<name>.zip` is stored beside it as `<name>.zip.json`
ARTIFACT_HASH = "sha256"

# Coordinator: the fleet's web server and the clients of the runners (see runner/coordinator.py, runner/coordination.py)
COORDINATOR_DEFAULT_HOST = "127.0.0.1"  # not exposed by default: there is no authentication
COORDINATOR_DEFAULT_PORT = 8080
COORDINATOR_DEFAULT_DATA_DIR = Path(
    "coordinator"
)  # artifacts are stored in `<data dir>/<runner>/<commit>/files/<tree>/`
COORDINATOR_ROUTE_ARTIFACTS = "artifacts"
COORDINATOR_ROUTE_CLAIMS = "claims"
COORDINATOR_ROUTE_STATUS = "status"
COORDINATOR_ROUTE_RUNS = "runs"
COORDINATOR_ROUTE_RUN_FAILED = "failed"
COORDINATOR_ROUTE_RUNNERS = "runners"  # runners announce themselves here
COORDINATOR_ROUTE_LEAVE = "leave"
COORDINATOR_OFFER_TIMEOUT = 5.0  # seconds a runner has to answer an offer
COORDINATOR_NEGOTIATION_TIMEOUT = 30.0  # seconds a claim waits for another claim's search for a runner
COORDINATOR_STATE_UNCLAIMED = "unclaimed"  # no runner took the job (yet)
COORDINATOR_STATE_RUNNING = "running"  # a runner took the job and has not reported its end
COORDINATOR_MAX_UPLOAD = 1024**3  # bytes of one artifact
COORDINATOR_MAX_BODY = 64 * 1024  # bytes of a JSON request
COORDINATOR_CHUNK = 1024 * 1024
COORDINATOR_POLL_INTERVAL = 1.0  # seconds between asking about a job another runner owns
COORDINATOR_WAIT_TIMEOUT = 3600.0  # seconds to wait for one such job
COORDINATOR_REQUEST_TIMEOUT = 30.0  # seconds of one request
COORDINATOR_NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._@+=-]*"  # one path component: runner, commit, tree, job, artifact

# Environment variables that tell the processes of a run about their runner (see runner/executors)
ENV_RUNNER_NAME = "PYCI_RUNNER"
ENV_RUNNER_TAGS = "PYCI_RUNNER_TAGS"  # comma separated
ENV_COORDINATOR = "PYCI_COORDINATOR"  # base URL of the coordinator, if there is one
ENV_EXECUTOR = "PYCI_EXECUTOR"
ENV_DOCKER_HOST = "DOCKER_HOST"
ENV_LIST_SEPARATOR = ","
ENV_REPO = "PYCI_REPO"  # which repository and branch the runner watches (see runner/presence.py)
ENV_CONTAINER_PYCI_DIR = "PYCI_CONTAINER_PYCI_DIR"  # where the container engine finds this runner's `pyci` package
ENV_CONTAINER_OPTIONS = "PYCI_CONTAINER_OPTIONS"  # extra arguments of `docker run`, one per line
ENV_VOLUMES = "PYCI_VOLUMES"  # the runner's `volumes`, one per line
ENV_VOLUMES_SEPARATOR = "\n"
ENV_TREE_DIR = "PYCI_TREE_DIR"  # set in a job's container: the job tree's shared directory on the volume

# Containers: jobs that declare an image run in `docker run` / `podman run` (see runner/container.py)
CONTAINER_PYTHON = "python3"  # the interpreter the image must provide
CONTAINER_PYCI_MOUNT = "/opt/pyci"  # where the runner's `pyci` package appears inside the container
CONTAINER_USERNS_PODMAN = "--userns=keep-id"  # rootless podman: the container user is the runner's user
CONTAINER_VOLUME_PREFIX = "pyci"  # anonymous volumes become `pyci-<runner>-<commit>-<tree>-<n>`
CONTAINER_ROOT_USER = "0:0"  # to hand a fresh volume to the runner's user

# Presence: runners that tell the coordinator they are there and answer its offers (see runner/presence.py)
PRESENCE_ROUTE_RUNNERS = "runners"  # the runner's own listener: `POST /runners/<name>/offer` and `/release`
PRESENCE_ROUTE_OFFER = "offer"
PRESENCE_ROUTE_RELEASE = "release"
PRESENCE_INTERVAL = 10.0  # seconds between the announcements of a runner
PRESENCE_TTL_FACTOR = 3  # the coordinator forgets a runner after this many missed announcements
PRESENCE_RESERVATION_TTL = 60.0  # seconds a runner keeps a slot it promised to a tree that has not shown up
