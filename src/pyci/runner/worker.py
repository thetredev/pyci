"""Worker process: loads the user's ci.py, fires the job lifecycle hooks and runs the job trees.

`python -m pyci.runner.worker <repo_path> <commit> [<run_dir>]` is the run itself. It first makes the
project's "run" venv (`<run_dir>/venvs/run`, with the project's dependencies) and re-executes itself there
as `--supervised`, so that ci.py can import the project's dependencies at module level. The supervisor
imports ci.py to discover the jobs, fires `job_started`, starts one subprocess per job tree and fires
`job_finished`. Each tree runs in its own venv under `<run_dir>/venvs` as
`python -m pyci.runner.worker --jobs a,b <repo_path> <commit> <run_dir>`, re-importing ci.py there. All of
them get the runner's own `pyci` through PYTHONPATH.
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
from pyci.command import RUN_DIR_ENV
from pyci.git_settings import ResolvedGitSettings
from pyci.registry import WorkspacePreparer
from pyci.runner.venv import ensure_venv, pyci_path_shim
from pyci.runner.workspace import origin_url, prepare_workspace

PIPELINE_FILE = "ci.py"
RUN_VENV = "run"


def load_pipeline(repo_path: Path) -> None:
    """Import the user's ci.py so its @on handlers register themselves."""
    pipeline = repo_path / PIPELINE_FILE
    if not pipeline.is_file():
        raise FileNotFoundError(f"{PIPELINE_FILE} not found in {repo_path}")
    spec = importlib.util.spec_from_file_location("user_ci", pipeline)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


class PipelineError(Exception):
    """Raised by the run when one or more job trees failed."""


def _tree_name(tree: list[str]) -> str:
    return f"tree-{tree[0]}"


def _fresh_file_store(directory: Path) -> FileStore:
    """An empty store at `directory`: files of an earlier run of the same commit must not leak in."""
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    return FileStore(directory)


def _workspace_preparer(repo_path: Path, commit: str, run_dir: Path) -> WorkspacePreparer:
    def prepare(name: str, git: ResolvedGitSettings, context: Context) -> Path:
        return prepare_workspace(run_dir / "workspaces" / name, git, origin_url(repo_path), commit)

    return prepare


def _venv_environment(venv_dir: Path, run_dir: Path) -> dict[str, str]:
    """The environment for a process running in the venv: the runner's `pyci` on PYTHONPATH, no outer venv.

    `PYCI_RUN_DIR` names the run directory, which `pyci.command` refuses to leave."""
    environment = dict(os.environ)
    environment.pop("VIRTUAL_ENV", None)
    environment[RUN_DIR_ENV] = str(run_dir.resolve())
    shim = str(pyci_path_shim(venv_dir))
    environment["PYTHONPATH"] = os.pathsep.join(filter(None, [shim, environment.get("PYTHONPATH")]))
    return environment


def _run_tree_process(repo_path: Path, commit: str, run_dir: Path, tree: list[str]) -> bool:
    """Run one job tree in its own venv and process; the venv lives under `run_dir`."""
    logger = logging.getLogger("pyci")
    venv_dir = run_dir / "venvs" / _tree_name(tree)
    try:
        python = ensure_venv(venv_dir, repo_path)
        environment = _venv_environment(venv_dir, run_dir)
        command = [
            str(python),
            "-m",
            "pyci.runner.worker",
            "--jobs",
            ",".join(tree),
            str(repo_path),
            commit,
            str(run_dir),
        ]
        logger.info("Tree %s: running %s in %s", tree[0], tree, venv_dir)
        success = subprocess.run(command, cwd=repo_path, env=environment).returncode == 0
    except Exception:
        logger.exception("Tree %s failed to start", tree[0])
        return False
    logger.info("Tree %s finished: %s", tree[0], "success" if success else "failed")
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


def run_tree(repo_path: Path, commit: str, run_dir: Path, jobs: list[str]) -> bool:
    """Inside a tree's venv: run the given jobs (one tree) in dependency order."""
    context = Context(
        repo_path=repo_path, commit=commit, file_store=_fresh_file_store(run_dir / "files" / _tree_name(jobs))
    )
    try:
        load_pipeline(repo_path)
        default_registry.run_jobs(context, prepare=_workspace_preparer(repo_path, commit, run_dir), only=jobs)
    except Exception:
        context.logger.exception("Job tree %s failed", jobs)
        return False
    return True


def run_job(repo_path: Path, commit: str, run_dir: Path | None = None) -> bool:
    """Fire job_started, run every job tree in its own venv, then job_finished (which always fires).

    `run_dir` (default: next to the checkout) holds the per-run `workspaces/` and `venvs/`.
    """
    run_dir = run_dir if run_dir is not None else repo_path.parent
    context = Context(repo_path=repo_path, commit=commit, file_store=_fresh_file_store(run_dir / "files" / "hooks"))
    success = True
    try:
        load_pipeline(repo_path)
        default_registry.dispatch(context, Hook(HookType.JOB_STARTED))
        run_trees(repo_path, commit, run_dir, default_registry.job_trees())
    except Exception:
        context.logger.exception("Job failed")
        success = False
    finally:
        default_registry.dispatch(
            context, Hook(HookType.JOB_FINISHED, Payload(status="success" if success else "failed"))
        )
    return success


def bootstrap(repo_path: Path, commit: str, run_dir: Path) -> bool:
    """Run the supervisor in the project's "run" venv, so ci.py can import the project's dependencies."""
    venv_dir = run_dir / "venvs" / RUN_VENV
    logger = logging.getLogger("pyci")
    logger.info("Preparing the run environment for commit %s", commit)
    try:
        python = ensure_venv(venv_dir, repo_path)
        command = [str(python), "-m", "pyci.runner.worker", "--supervised", str(repo_path), commit, str(run_dir)]
        logger.info("Starting the run in %s", venv_dir)
        return subprocess.run(command, cwd=repo_path, env=_venv_environment(venv_dir, run_dir)).returncode == 0
    except Exception:
        logger.exception("Could not prepare the run environment")
        return False


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="pyci.runner.worker")
    parser.add_argument("repo_path")
    parser.add_argument("commit")
    parser.add_argument("run_dir", nargs="?")
    parser.add_argument("--jobs", help="comma-separated job tree to run in this process (set by the worker itself)")
    parser.add_argument("--supervised", action="store_true", help="already inside the run venv (set by the worker)")
    args = parser.parse_args(argv)
    sys.path.insert(0, args.repo_path)
    repo_path = Path(args.repo_path)
    run_dir = Path(args.run_dir) if args.run_dir else repo_path.parent
    if args.jobs:
        return 0 if run_tree(repo_path, args.commit, run_dir, args.jobs.split(",")) else 1
    if args.supervised:
        return 0 if run_job(repo_path, args.commit, run_dir) else 1
    return 0 if bootstrap(repo_path, args.commit, run_dir) else 1


if __name__ == "__main__":
    raise SystemExit(main())
