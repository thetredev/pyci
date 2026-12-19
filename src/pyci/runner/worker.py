"""Worker process: loads the user's ci.py, fires the job lifecycle hooks and runs the job trees.

`python -m pyci.runner.worker <repo_path> <commit> [<run_dir>]` is the run itself. It first makes the
project's "run" venv (`<run_dir>/venvs/run`, with the project's dependencies) and re-executes itself there
as `--supervised`, so that ci.py can import the project's dependencies at module level. The supervisor
imports ci.py to discover the jobs, fires `job_started`, starts one subprocess per job tree and fires
`job_finished`. Each tree runs in its own venv under `<run_dir>/venvs` as
`python -m pyci.runner.worker --jobs a,b <repo_path> <commit> <run_dir>`, re-importing ci.py there. All of
them get the runner's own `pyci` through PYTHONPATH. A job that declares an image is called inside a container
instead (`--container-job`, see `container.py`); everything else, including the pipeline, runs here.
"""

import argparse
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pyci import Context, FileStore, Hook, HookType, Payload, default_registry
from pyci.constants import (
    COMMAND_RUN_DIR_ENV,
    CONTAINER_EXECUTORS,
    ENV_CONTAINER_OPTIONS,
    ENV_CONTAINER_PYCI_DIR,
    ENV_EXECUTOR,
    ENV_PYTHONPATH,
    ENV_RUNNER_NAME,
    ENV_TREE_DIR,
    ENV_VIRTUAL_ENV,
    ENV_VOLUMES,
    ENV_VOLUMES_SEPARATOR,
    LOGGER_FRAMEWORK,
    RUN_FILES_DIR,
    RUN_HOOKS_STORE,
    RUN_STATUS_FAILED,
    RUN_STATUS_SUCCESS,
    RUN_TREE_PREFIX,
    RUN_VENV,
    RUN_VENVS_DIR,
    RUN_WORKSPACES_DIR,
    WORKER_FLAG_CONTAINER_JOB,
    WORKER_FLAG_FILES,
    WORKER_FLAG_JOB_REPO,
    WORKER_FLAG_JOBS,
    WORKER_FLAG_SUPERVISED,
    WORKER_LOG_FORMAT,
    WORKER_MODULE,
    WORKER_PIPELINE_FILE,
    WORKER_PIPELINE_MODULE,
)
from pyci.git_settings import ResolvedGitSettings
from pyci.registry import WorkspacePreparer
from pyci.runner.container import ContainerJobs
from pyci.runner.coordination import CoordinatorClient, CoordinatorError, coordination_from_environment
from pyci.runner.venv import ensure_venv, pyci_path_shim
from pyci.runner.workspace import origin_url, prepare_workspace


def load_pipeline(repo_path: Path) -> None:
    """Import the user's ci.py so its @on handlers register themselves."""
    pipeline = repo_path / WORKER_PIPELINE_FILE
    if not pipeline.is_file():
        raise FileNotFoundError(f"{WORKER_PIPELINE_FILE} not found in {repo_path}")
    spec = importlib.util.spec_from_file_location(WORKER_PIPELINE_MODULE, pipeline)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


class PipelineError(Exception):
    """Raised by the run when one or more job trees failed."""


def _tree_name(tree: list[str]) -> str:
    return f"{RUN_TREE_PREFIX}{tree[0]}"


def _fresh_file_store(directory: Path) -> FileStore:
    """An empty store at `directory`: files of an earlier run of the same commit must not leak in."""
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    return FileStore(directory)


def _workspace_preparer(repo_path: Path, commit: str, run_dir: Path) -> WorkspacePreparer:
    def prepare(name: str, git: ResolvedGitSettings, context: Context) -> Path:
        return prepare_workspace(run_dir / RUN_WORKSPACES_DIR / name, git, origin_url(repo_path), commit)

    return prepare


def _venv_environment(venv_dir: Path, run_dir: Path) -> dict[str, str]:
    """The environment for a process running in the venv: the runner's `pyci` on PYTHONPATH, no outer venv.

    `PYCI_RUN_DIR` names the run directory, which `pyci.command` refuses to leave."""
    environment = dict(os.environ)
    environment.pop(ENV_VIRTUAL_ENV, None)
    environment[COMMAND_RUN_DIR_ENV] = str(run_dir.resolve())
    shim = str(pyci_path_shim(venv_dir))
    environment[ENV_PYTHONPATH] = os.pathsep.join(filter(None, [shim, environment.get(ENV_PYTHONPATH)]))
    return environment


def _run_tree_subprocess(repo_path: Path, commit: str, run_dir: Path, tree: list[str], venv_dir: Path) -> bool:
    python = ensure_venv(venv_dir, repo_path)
    environment = _venv_environment(venv_dir, run_dir)
    command = [
        str(python),
        "-m",
        WORKER_MODULE,
        WORKER_FLAG_JOBS,
        ",".join(tree),
        str(repo_path),
        commit,
        str(run_dir),
    ]
    logging.getLogger(LOGGER_FRAMEWORK).info("Tree %s: running %s in %s", tree[0], tree, venv_dir)
    return subprocess.run(command, cwd=repo_path, env=environment).returncode == 0


def _run_tree_process(repo_path: Path, commit: str, run_dir: Path, tree: list[str]) -> bool:
    """Run one job tree in its own venv and process."""
    logger = logging.getLogger(LOGGER_FRAMEWORK)
    venv_dir = run_dir / RUN_VENVS_DIR / _tree_name(tree)
    try:
        success = _run_tree_subprocess(repo_path, commit, run_dir, tree, venv_dir)
    except Exception:
        logger.exception("Tree %s failed to start", tree[0])
        return False
    logger.info("Tree %s finished: %s", tree[0], RUN_STATUS_SUCCESS if success else RUN_STATUS_FAILED)
    return success


def run_trees(repo_path: Path, commit: str, run_dir: Path, trees: list[list[str]]) -> None:
    """Run every tree in parallel, each in its own venv. A failing tree does not stop the others."""
    if not trees:
        return
    with ThreadPoolExecutor(max_workers=len(trees)) as pool:
        results = list(pool.map(lambda tree: _run_tree_process(repo_path, commit, run_dir, tree), trees))
    failed = [tree[0] for tree, success in zip(trees, results, strict=True) if not success]
    if failed:
        raise PipelineError(f"job trees failed: {failed}")


def _container_jobs(repo_path: Path, commit: str, run_dir: Path) -> ContainerJobs | None:
    """How jobs with an image run: in `docker` / `podman` if that is the runner's executor, else not at all."""
    program = os.environ.get(ENV_EXECUTOR)
    if program not in CONTAINER_EXECUTORS:
        return None
    volumes = [spec for spec in os.environ.get(ENV_VOLUMES, "").split(ENV_VOLUMES_SEPARATOR) if spec]
    options = [line for line in os.environ.get(ENV_CONTAINER_OPTIONS, "").split("\n") if line]
    pyci_dir = os.environ.get(ENV_CONTAINER_PYCI_DIR)
    runner = os.environ.get(ENV_RUNNER_NAME, "")
    return ContainerJobs(
        program, runner, repo_path, commit, run_dir, volumes, Path(pyci_dir) if pyci_dir else None, options
    )


def run_container_job(repo_path: Path, commit: str, name: str, job_repo: Path, files: Path) -> bool:
    """Inside a job's container: call the one job `name`, in the job's repo and files, and nothing else."""
    tree_dir = os.environ.get(ENV_TREE_DIR)
    context = Context(
        repo_path=job_repo, commit=commit, file_store=FileStore(files), tree_dir=Path(tree_dir) if tree_dir else None
    )
    try:
        if context.tree_dir is not None:
            context.tree_dir.mkdir(parents=True, exist_ok=True)  # whichever job of the tree comes first makes it
        load_pipeline(repo_path)
        default_registry.call_job(name, context)
    except Exception:
        context.logger.exception("Job %s failed in its container", name)
        return False
    return True


def run_tree(repo_path: Path, commit: str, run_dir: Path, jobs: list[str]) -> bool:
    """Inside a tree's venv: run the given jobs (one tree) in dependency order."""
    context = Context(
        repo_path=repo_path, commit=commit, file_store=_fresh_file_store(run_dir / RUN_FILES_DIR / _tree_name(jobs))
    )
    containers = _container_jobs(repo_path, commit, run_dir)
    try:
        load_pipeline(repo_path)
        dispatcher, artifacts = coordination_from_environment(os.environ, commit)
        default_registry.run_jobs(
            context,
            prepare=_workspace_preparer(repo_path, commit, run_dir),
            only=jobs,
            dispatcher=dispatcher,
            artifacts=artifacts,
            containers=containers,
        )
    except Exception:
        context.logger.exception("Job tree %s failed", jobs)
        return False
    finally:
        if containers is not None:
            containers.cleanup()
    return True


def _announce_failed_run(commit: str) -> None:
    """Tell the fleet this run failed, so runners that wait for jobs nobody took stop waiting."""
    dispatcher, _ = coordination_from_environment(os.environ, commit)
    if isinstance(dispatcher, CoordinatorClient):
        try:
            dispatcher.fail_run()
        except CoordinatorError:
            logging.getLogger(LOGGER_FRAMEWORK).exception("Could not tell the coordinator that the run failed")


def run_job(repo_path: Path, commit: str, run_dir: Path | None = None) -> bool:
    """Fire job_started, run every job tree in its own venv, then job_finished (which always fires).

    `run_dir` (default: next to the checkout) holds the per-run `workspaces/` and `venvs/`.
    """
    run_dir = run_dir if run_dir is not None else repo_path.parent
    context = Context(
        repo_path=repo_path, commit=commit, file_store=_fresh_file_store(run_dir / RUN_FILES_DIR / RUN_HOOKS_STORE)
    )
    success = True
    try:
        load_pipeline(repo_path)
        default_registry.dispatch(context, Hook(HookType.JOB_STARTED))
        run_trees(repo_path, commit, run_dir, default_registry.job_trees())
    except Exception:
        context.logger.exception("Job failed")
        success = False
    finally:
        if not success:
            _announce_failed_run(commit)
        default_registry.dispatch(
            context, Hook(HookType.JOB_FINISHED, Payload(status=RUN_STATUS_SUCCESS if success else RUN_STATUS_FAILED))
        )
    return success


def bootstrap(repo_path: Path, commit: str, run_dir: Path) -> bool:
    """Run the supervisor in the project's "run" venv, so ci.py can import the project's dependencies."""
    venv_dir = run_dir / RUN_VENVS_DIR / RUN_VENV
    logger = logging.getLogger(LOGGER_FRAMEWORK)
    logger.info("Preparing the run environment for commit %s", commit)
    try:
        python = ensure_venv(venv_dir, repo_path)
        command = [str(python), "-m", WORKER_MODULE, WORKER_FLAG_SUPERVISED, str(repo_path), commit, str(run_dir)]
        logger.info("Starting the run in %s", venv_dir)
        return subprocess.run(command, cwd=repo_path, env=_venv_environment(venv_dir, run_dir)).returncode == 0
    except Exception:
        logger.exception("Could not prepare the run environment")
        return False


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format=WORKER_LOG_FORMAT)
    parser = argparse.ArgumentParser(prog=WORKER_MODULE)
    parser.add_argument("repo_path")
    parser.add_argument("commit")
    parser.add_argument("run_dir", nargs="?")
    parser.add_argument(
        WORKER_FLAG_JOBS, help="comma-separated job tree to run in this process (set by the worker itself)"
    )
    parser.add_argument(
        WORKER_FLAG_SUPERVISED, action="store_true", help="already inside the run venv (set by the worker)"
    )
    parser.add_argument(WORKER_FLAG_CONTAINER_JOB, help="run this one job, inside its container (set by the worker)")
    parser.add_argument(WORKER_FLAG_JOB_REPO, help="the container job's repo path (set by the worker)")
    parser.add_argument(WORKER_FLAG_FILES, help="the container job's files directory (set by the worker)")
    args = parser.parse_args(argv)
    sys.path.insert(0, args.repo_path)
    repo_path = Path(args.repo_path)
    run_dir = Path(args.run_dir) if args.run_dir else repo_path.parent
    if args.container_job:
        return (
            0
            if run_container_job(repo_path, args.commit, args.container_job, Path(args.job_repo), Path(args.files))
            else 1
        )
    if args.jobs:
        return 0 if run_tree(repo_path, args.commit, run_dir, args.jobs.split(",")) else 1
    if args.supervised:
        return 0 if run_job(repo_path, args.commit, run_dir) else 1
    return 0 if bootstrap(repo_path, args.commit, run_dir) else 1


if __name__ == "__main__":
    raise SystemExit(main())
