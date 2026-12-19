import subprocess
from pathlib import Path

import pytest

from pyci.constants import GIT_DIR_NAME, GIT_EXECUTABLE
from pyci.git_settings import GitStrategy, ResolvedGitSettings, SubmoduleStrategy
from pyci.runner.workspace import origin_url, prepare_workspace


def git(path: Path, *args: str) -> str:
    env = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always"]
    return subprocess.run(
        [GIT_EXECUTABLE, *env, *args], cwd=path, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit_file(repo: Path, name: str, content: str) -> str:
    (repo / name).write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", f"add {name}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture(autouse=True)
def allow_file_submodules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    path = tmp_path / "origin"
    path.mkdir()
    git(path, "init", "-b", "main")
    commit_file(path, "one.txt", "1")
    commit_file(path, "two.txt", "2")
    return path


def settings(
    strategy: GitStrategy = GitStrategy.FETCH,
    depth: int | None = None,
    submodule_strategy: SubmoduleStrategy = SubmoduleStrategy.NONE,
    submodule_depth: int | None = None,
) -> ResolvedGitSettings:
    return ResolvedGitSettings(strategy, depth, submodule_strategy, submodule_depth)


def test_origin_url(tmp_path: Path, origin: Path) -> None:
    clone = tmp_path / "clone"
    subprocess.run([GIT_EXECUTABLE, "clone", "--quiet", str(origin), str(clone)], check=True)
    assert origin_url(clone) == str(origin)


def test_clone_checks_out_the_commit_in_full(tmp_path: Path, origin: Path) -> None:
    head = git(origin, "rev-parse", "HEAD")
    workspace = tmp_path / "ws"
    assert prepare_workspace(workspace, settings(strategy=GitStrategy.CLONE), str(origin), head) == workspace
    assert git(workspace, "rev-parse", "HEAD") == head
    assert (workspace / "two.txt").read_text() == "2"
    assert git(workspace, "rev-list", "--count", "HEAD") == "2"


def test_clone_wipes_an_existing_workspace(tmp_path: Path, origin: Path) -> None:
    head = git(origin, "rev-parse", "HEAD")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "stale.txt").write_text("old")
    prepare_workspace(workspace, settings(strategy=GitStrategy.CLONE), str(origin), head)
    assert not (workspace / "stale.txt").exists()


def test_depth_makes_a_shallow_checkout(tmp_path: Path, origin: Path) -> None:
    head = git(origin, "rev-parse", "HEAD")
    workspace = tmp_path / "ws"
    prepare_workspace(workspace, settings(strategy=GitStrategy.CLONE, depth=1), f"file://{origin}", head)
    assert git(workspace, "rev-list", "--count", "HEAD") == "1"
    assert git(workspace, "rev-parse", "--is-shallow-repository") == "true"


def test_depth_zero_means_full_history(tmp_path: Path, origin: Path) -> None:
    head = git(origin, "rev-parse", "HEAD")
    workspace = tmp_path / "ws"
    prepare_workspace(workspace, settings(strategy=GitStrategy.CLONE, depth=0), f"file://{origin}", head)
    assert git(workspace, "rev-list", "--count", "HEAD") == "2"


def test_fetch_reuses_the_workspace_and_updates_it(tmp_path: Path, origin: Path) -> None:
    workspace = tmp_path / "ws"
    first = git(origin, "rev-parse", "HEAD")
    prepare_workspace(workspace, settings(strategy=GitStrategy.FETCH), str(origin), first)
    (workspace / "untracked.txt").write_text("x")
    (workspace / GIT_DIR_NAME / "marker").write_text("kept")
    second = commit_file(origin, "three.txt", "3")
    prepare_workspace(workspace, settings(strategy=GitStrategy.FETCH), str(origin), second)
    assert git(workspace, "rev-parse", "HEAD") == second
    assert (workspace / "three.txt").exists()
    assert not (workspace / "untracked.txt").exists()  # cleaned like GitLab's default
    assert (workspace / GIT_DIR_NAME / "marker").exists()  # but the repository was reused, not recloned


def test_none_keeps_the_workspace_untouched(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    assert prepare_workspace(workspace, settings(strategy=GitStrategy.NONE), "unused", "unused") == workspace
    assert workspace.is_dir()
    (workspace / "keep.txt").write_text("k")
    prepare_workspace(workspace, settings(strategy=GitStrategy.NONE), "unused", "unused")
    assert (workspace / "keep.txt").read_text() == "k"


def test_empty_gives_a_new_empty_directory(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "old.txt").write_text("o")
    prepare_workspace(workspace, settings(strategy=GitStrategy.EMPTY), "unused", "unused")
    assert list(workspace.iterdir()) == []


@pytest.fixture
def with_submodule(tmp_path: Path, origin: Path) -> tuple[Path, str]:
    inner = tmp_path / "inner"
    inner.mkdir()
    git(inner, "init", "-b", "main")
    commit_file(inner, "inner.txt", "i")
    git(origin, "submodule", "add", str(inner), "sub")
    git(origin, "commit", "-m", "add submodule")
    return origin, git(origin, "rev-parse", "HEAD")


@pytest.mark.parametrize(
    ("strategy", "populated"),
    [(SubmoduleStrategy.NONE, False), (SubmoduleStrategy.NORMAL, True), (SubmoduleStrategy.RECURSIVE, True)],
)
def test_submodule_strategy(
    tmp_path: Path, with_submodule: tuple[Path, str], strategy: SubmoduleStrategy, populated: bool
) -> None:
    repo, head = with_submodule
    workspace = tmp_path / "ws"
    prepare_workspace(workspace, settings(strategy=GitStrategy.CLONE, submodule_strategy=strategy), str(repo), head)
    assert (workspace / "sub" / "inner.txt").exists() is populated


def test_submodule_depth(tmp_path: Path, with_submodule: tuple[Path, str]) -> None:
    repo, head = with_submodule
    workspace = tmp_path / "ws"
    prepare_workspace(
        workspace,
        settings(strategy=GitStrategy.CLONE, submodule_strategy=SubmoduleStrategy.NORMAL, submodule_depth=1),
        str(repo),
        head,
    )
    assert (workspace / "sub" / "inner.txt").exists()


def test_failing_git_raises(tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        prepare_workspace(tmp_path / "ws", settings(strategy=GitStrategy.CLONE), str(tmp_path / "missing"), "abc")
