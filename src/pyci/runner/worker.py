"""Worker process: loads the user's ci.py and fires the job lifecycle events.

Invoked as `python -m pyci.runner.worker <repo_path> <commit> [<workspaces_dir>]` inside the CI venv, so user
code and the runner share one installation of the PyCI framework.
"""

import importlib.util
import logging
import sys
from pathlib import Path

from pyci import Context, Event, EventType, default_registry
from pyci.git_settings import ResolvedGitSettings
from pyci.runner.workspace import origin_url, prepare_workspace

PIPELINE_FILE = "ci.py"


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


def run_job(repo_path: Path, commit: str, workspaces_dir: Path | None = None) -> bool:
    """Fire job_started, run the jobs in dependency order, stopping at the first failure. job_finished always fires."""
    context = Context(repo_path=repo_path, commit=commit)
    success = True
    try:
        load_pipeline(repo_path)
        default_registry.dispatch(context, Event(EventType.JOB_STARTED))
        workspaces = workspaces_dir if workspaces_dir is not None else repo_path.parent / "workspaces"

        def prepare(name: str, git: ResolvedGitSettings, job_context: Context) -> Path:
            return prepare_workspace(workspaces / name, git, origin_url(repo_path), commit)

        default_registry.run_jobs(context, prepare=prepare)
    except Exception:
        context.logger.exception("Job failed")
        success = False
    finally:
        default_registry.dispatch(
            context, Event(EventType.JOB_FINISHED, {"status": "success" if success else "failed"})
        )
    return success


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    repo_path, commit, *rest = argv if argv is not None else sys.argv[1:]
    sys.path.insert(0, repo_path)
    workspaces_dir = Path(rest[0]) if rest else None
    return 0 if run_job(Path(repo_path), commit, workspaces_dir) else 1


if __name__ == "__main__":
    raise SystemExit(main())
