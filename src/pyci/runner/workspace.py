"""Per-job workspaces: prepare a job's working tree according to its git settings.

Git's output goes to the process' stdout/stderr, which the executor writes to `job.log`.
"""

import shutil
import subprocess
from pathlib import Path

from pyci.constants import GIT_DIR_NAME, GIT_EXECUTABLE, GIT_FETCH_HEAD, GIT_REMOTE_ORIGIN
from pyci.git_settings import GitStrategy, ResolvedGitSettings, SubmoduleStrategy


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run([GIT_EXECUTABLE, *args], cwd=cwd, check=True)


def origin_url(repo_path: Path) -> str:
    """The URL the shared checkout was cloned from."""
    result = subprocess.run(
        [GIT_EXECUTABLE, "remote", "get-url", GIT_REMOTE_ORIGIN],
        cwd=repo_path,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _depth_args(depth: int | None) -> list[str]:
    return [f"--depth={depth}"] if depth else []  # None and 0 both mean a full history


def _fetch_commit(workspace: Path, url: str, commit: str, depth: int | None) -> None:
    if not (workspace / GIT_DIR_NAME).exists():
        workspace.mkdir(parents=True, exist_ok=True)
        _git(["init", "--quiet"], workspace)
        _git(["remote", "add", GIT_REMOTE_ORIGIN, url], workspace)
    _git(["remote", "set-url", GIT_REMOTE_ORIGIN, url], workspace)
    _git(["fetch", "--quiet", *_depth_args(depth), GIT_REMOTE_ORIGIN, commit], workspace)
    _git(["checkout", "--quiet", "--force", "--detach", GIT_FETCH_HEAD], workspace)
    _git(["clean", "-ffdxq"], workspace)


def _update_submodules(workspace: Path, settings: ResolvedGitSettings) -> None:
    if settings.submodule_strategy is SubmoduleStrategy.NONE:
        return
    args = ["submodule", "update", "--init", *_depth_args(settings.submodule_depth)]
    if settings.submodule_strategy is SubmoduleStrategy.RECURSIVE:
        args.append("--recursive")
    _git(
        ["submodule", "sync", *(["--recursive"] if settings.submodule_strategy is SubmoduleStrategy.RECURSIVE else [])],
        workspace,
    )
    _git(args, workspace)


def prepare_workspace(workspace: Path, settings: ResolvedGitSettings, url: str, commit: str) -> Path:
    """Make `workspace` ready for a job (GIT_STRATEGY semantics) and return it."""
    match settings.strategy:
        case GitStrategy.EMPTY:
            shutil.rmtree(workspace, ignore_errors=True)
            workspace.mkdir(parents=True)
        case GitStrategy.NONE:
            workspace.mkdir(parents=True, exist_ok=True)
        case GitStrategy.CLONE | GitStrategy.FETCH:
            if settings.strategy is GitStrategy.CLONE:
                shutil.rmtree(workspace, ignore_errors=True)
            _fetch_commit(workspace, url, commit, settings.depth)
            _update_submodules(workspace, settings)
    return workspace
