import subprocess
from pathlib import Path

import pytest

from pyci import default_registry
from pyci.constants import (
    COMMAND_RUN_DIR_ENV,
    CONFIG_DEFAULT_BUILDS_DIR,
    GIT_EXECUTABLE,
    RUN_FILES_DIR,
    RUN_REPO_DIR,
    RUN_STATUS_FAILED,
    RUN_STATUS_SUCCESS,
    RUN_TREE_PREFIX,
    RUN_VENV,
    RUN_VENVS_DIR,
    RUN_WORKSPACES_DIR,
    VENV_REQUIREMENTS_FILE,
    WORKER_FLAG_JOBS,
    WORKER_FLAG_SUPERVISED,
    WORKER_PIPELINE_FILE,
)
from pyci.git_settings import GitSettings
from pyci.runner import worker
from pyci.runner.config import RunnerConfig
from pyci.runner.executors import LocalExecutor
from pyci.runner.poller import Job

PASSING = """
import pyci
from pyci import HookType

@pyci.job()
def test(ctx):
    (ctx.repo_path / "marker.txt").write_text(ctx.commit)

@pyci.on(HookType.JOB_FINISHED)
def done(ctx, hook):
    (ctx.repo_path / "status.txt").write_text(hook.payload["status"])
"""

FAILING = PASSING.replace('(ctx.repo_path / "marker.txt").write_text(ctx.commit)', "raise RuntimeError")


@pytest.fixture(autouse=True)
def clean_registry():
    def reset() -> None:
        default_registry._handlers.clear()
        default_registry._jobs.clear()
        default_registry._job_git.clear()
        for attribute in ("_job_tags", "_job_images", "_job_uploads", "_job_downloads"):
            getattr(default_registry, attribute).clear()
        default_registry._git_defaults.value = GitSettings()

    reset()
    yield
    reset()


def make_repo(path: Path, ci_source: str | None) -> str:
    path.mkdir()

    def git(*args: str) -> str:
        env = ["-c", "user.name=t", "-c", "user.email=t@t"]
        out = subprocess.run([GIT_EXECUTABLE, *env, *args], cwd=path, check=True, capture_output=True)
        return out.stdout.decode().strip()

    git("init", "-b", "main")
    if ci_source is not None:
        (path / WORKER_PIPELINE_FILE).write_text(ci_source)
    git("add", "-A")
    git("commit", "--allow-empty", "-m", "init")
    return git("rev-parse", "HEAD")


def test_run_job_success(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, PASSING)
    assert worker.run_job(repo, "abc")
    assert (repo / "marker.txt").read_text() == "abc"
    assert (repo / "status.txt").read_text() == RUN_STATUS_SUCCESS


def test_run_job_failure_still_fires_job_finished(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, FAILING)
    assert not worker.run_job(repo, "abc")
    assert (repo / "status.txt").read_text() == RUN_STATUS_FAILED


def test_missing_ci_py_fails(tmp_path: Path) -> None:
    assert not worker.run_job(tmp_path, "abc")


def test_worker_main(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, PASSING)
    assert worker.main([str(repo), "abc"]) == 0


@pytest.mark.parametrize(("source", "expected"), [(PASSING, True), (FAILING, False), (None, False)])
def test_local_executor_end_to_end(tmp_path: Path, source: str | None, expected: bool) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, source)
    job = Job(RunnerConfig("app", str(origin)), commit)
    result = LocalExecutor(tmp_path / CONFIG_DEFAULT_BUILDS_DIR).run(job)
    assert result.success is expected
    assert result.log_path.exists()
    if source is PASSING:
        marker = tmp_path / CONFIG_DEFAULT_BUILDS_DIR / "app" / commit / RUN_REPO_DIR / "marker.txt"
        assert marker.read_text() == commit


def test_local_executor_reports_clone_failure(tmp_path: Path) -> None:
    job = Job(RunnerConfig("app", str(tmp_path / "missing")), "abc")
    assert not LocalExecutor(tmp_path / CONFIG_DEFAULT_BUILDS_DIR).run(job).success


GIT_JOBS = """
import pyci

pyci.git.strategy = pyci.git.FETCH  # pipeline-wide: every job gets its own workspace

@pyci.job
def default_tree(ctx):
    assert ctx.repo_path.name == "default_tree", ctx.repo_path
    (ctx.repo_path / "default.txt").write_text("fetched")
    ctx.data = {"seen": ctx.repo_path.name}

@pyci.job.git.strategy(pyci.git.CLONE)
@pyci.job.git.depth(1)
@pyci.job.needs(default_tree)
def cloned(ctx):
    assert ctx.repo_path.name == "cloned", ctx.repo_path
    assert not (ctx.repo_path / "default.txt").exists()
    (ctx.repo_path / "marker.txt").write_text((ctx.repo_path / "ci.py").read_text()[:6] + str(ctx.data))

@pyci.job.git.strategy(pyci.git.EMPTY)
def emptied(ctx):
    assert list(ctx.repo_path.iterdir()) == []
"""


def test_run_job_prepares_workspaces_for_jobs_with_git_settings(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, GIT_JOBS)
    repo = tmp_path / CONFIG_DEFAULT_BUILDS_DIR / "app" / commit / RUN_REPO_DIR
    subprocess.run([GIT_EXECUTABLE, "clone", "--quiet", str(origin), str(repo)], check=True)
    workspaces = tmp_path / RUN_WORKSPACES_DIR
    assert worker.run_job(repo, commit, tmp_path)
    assert (workspaces / "default_tree" / "default.txt").read_text() == "fetched"
    assert not (repo / "default.txt").exists()
    assert (workspaces / "cloned" / "marker.txt").read_text() == "\nimpor{'seen': 'default_tree'}"
    assert (workspaces / "emptied").is_dir()


def test_worker_main_accepts_workspaces_dir(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, GIT_JOBS)
    repo = tmp_path / "repo"
    subprocess.run([GIT_EXECUTABLE, "clone", "--quiet", str(origin), str(repo)], check=True)
    assert worker.main([str(repo), commit, str(tmp_path / "run")]) == 0
    assert (tmp_path / "run" / RUN_WORKSPACES_DIR / "cloned").is_dir()


def test_local_executor_runs_git_jobs_end_to_end(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, GIT_JOBS)
    job = Job(RunnerConfig("app", str(origin)), commit)
    result = LocalExecutor(tmp_path / CONFIG_DEFAULT_BUILDS_DIR).run(job)
    assert result.success, result.log_path.read_text()
    assert (
        tmp_path / CONFIG_DEFAULT_BUILDS_DIR / "app" / commit / RUN_WORKSPACES_DIR / "cloned" / "marker.txt"
    ).exists()


TREES = """
import sys
import pyci

def record(ctx, name):
    (ctx.repo_path / f"{name}.prefix").write_text(sys.prefix)

@pyci.job
def a(ctx): record(ctx, "a")

@pyci.job.needs(a)
def b(ctx): record(ctx, "b")

@pyci.job
def c(ctx): record(ctx, "c")

@pyci.job
def d(ctx): record(ctx, "d")
"""


def test_each_job_tree_runs_in_its_own_venv(tmp_path: Path) -> None:
    repo = tmp_path / CONFIG_DEFAULT_BUILDS_DIR / "app" / "abc" / RUN_REPO_DIR
    make_repo(tmp_path / "origin", TREES)
    subprocess.run([GIT_EXECUTABLE, "clone", "--quiet", str(tmp_path / "origin"), str(repo)], check=True)
    assert worker.run_job(repo, "abc", repo.parent)
    prefixes = {name: (repo / f"{name}.prefix").read_text() for name in "abcd"}
    assert prefixes["a"] == prefixes["b"]  # a tree shares its venv
    assert len({prefixes["a"], prefixes["c"], prefixes["d"]}) == 3  # other trees get their own
    venvs = repo.parent / RUN_VENVS_DIR
    assert sorted(entry.name for entry in venvs.iterdir()) == [f"{RUN_TREE_PREFIX}{name}" for name in "acd"]
    assert {Path(prefix) for prefix in prefixes.values()} == {venvs / f"{RUN_TREE_PREFIX}{name}" for name in "acd"}


def test_a_failing_tree_does_not_stop_the_others(tmp_path: Path) -> None:
    source = TREES.replace('def c(ctx): record(ctx, "c")', "def c(ctx): raise RuntimeError")
    repo = tmp_path / "repo"
    make_repo(repo, source)
    assert not worker.run_job(repo, "abc")
    assert (repo / "d.prefix").exists()
    assert (repo / "b.prefix").exists()
    assert not (repo / "c.prefix").exists()


def test_run_trees_without_jobs_is_a_noop(tmp_path: Path) -> None:
    worker.run_trees(tmp_path, "abc", tmp_path, [])


def test_run_trees_reports_the_failed_trees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "_run_tree_process", lambda repo, commit, run_dir, tree: tree[0] != "bad")
    with pytest.raises(worker.PipelineError, match="'bad'"):
        worker.run_trees(tmp_path, "abc", tmp_path, [["good"], ["bad", "x"]])


def test_tree_process_that_cannot_start_counts_as_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(venv_dir: Path, repo_path: Path) -> Path:
        raise subprocess.CalledProcessError(1, "uv")

    monkeypatch.setattr(worker, "ensure_venv", broken)
    assert not worker._run_tree_process(tmp_path, "abc", tmp_path, ["a"])


def test_run_tree_runs_only_its_jobs_in_this_process(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, TREES)
    assert worker.run_tree(repo, "abc", tmp_path, ["a", "b"])
    assert (repo / "b.prefix").exists()
    assert not (repo / "c.prefix").exists()


def test_run_tree_reports_a_failure(tmp_path: Path) -> None:
    assert not worker.run_tree(tmp_path, "abc", tmp_path, ["a"])  # no ci.py


def test_worker_main_runs_a_single_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, TREES)
    assert worker.main([WORKER_FLAG_JOBS, "c", str(repo), "abc", str(tmp_path)]) == 0
    assert (repo / "c.prefix").exists()
    assert not (repo / "d.prefix").exists()


def test_run_tree_prepares_workspaces_under_the_run_dir(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, GIT_JOBS)
    repo = tmp_path / "repo"
    subprocess.run([GIT_EXECUTABLE, "clone", "--quiet", str(origin), str(repo)], check=True)
    assert worker.run_tree(repo, commit, tmp_path / "run", ["emptied"])
    assert (tmp_path / "run" / RUN_WORKSPACES_DIR / "emptied").is_dir()


FILES = """
import pyci

@pyci.job
def x(ctx):
    with ctx.files.open("abc.txt") as f:
        f.write("test")

@pyci.job.needs(x)
def y(ctx):
    with ctx.files.open("abc.txt") as f:
        (ctx.repo_path / "y.txt").write_text(f.read())

@pyci.job
def other(ctx):
    (ctx.repo_path / "other.txt").write_text(str(ctx.files.path("abc.txt").exists()))

@pyci.on(pyci.HookType.JOB_STARTED)
def started(ctx, hook):
    with ctx.files.open("hook.txt") as f:
        f.write("hello")

@pyci.on(pyci.HookType.JOB_FINISHED)
def finished(ctx, hook):
    with ctx.files.open("hook.txt") as f:
        (ctx.repo_path / "hook.txt").write_text(f.read())
"""


def test_files_are_shared_within_a_tree_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, FILES)
    assert worker.run_job(repo, "abc", tmp_path)
    assert (repo / "y.txt").read_text() == "test"  # x -> y: same tree
    assert (repo / "other.txt").read_text() == "False"  # another tree has its own store
    assert (tmp_path / RUN_FILES_DIR / f"{RUN_TREE_PREFIX}x" / "abc.txt").read_text() == "test"
    assert not (tmp_path / RUN_FILES_DIR / f"{RUN_TREE_PREFIX}other" / "abc.txt").exists()
    assert (repo / "hook.txt").read_text() == "hello"  # job_started -> job_finished hooks share one too


def test_rerunning_a_commit_starts_with_empty_stores(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, FILES)
    stale = tmp_path / RUN_FILES_DIR / f"{RUN_TREE_PREFIX}x"
    stale.mkdir(parents=True)
    (stale / "abc.txt").write_text("stale from an earlier run")
    assert worker.run_job(repo, "abc", tmp_path)
    assert (repo / "y.txt").read_text() == "test"  # not "stale from an earlier run" + "test"


DEPENDENT = """
import pyci
import pyci_demo_dependency

@pyci.job()
def test(ctx):
    (ctx.repo_path / "value.txt").write_text(str(pyci_demo_dependency.VALUE))
"""


def test_ci_py_can_import_requirements_txt_packages_at_module_level(tmp_path: Path, demo_wheel: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, DEPENDENT)
    (repo / VENV_REQUIREMENTS_FILE).write_text(f"{demo_wheel}\n")
    assert worker.main([str(repo), "abc", str(tmp_path / "run")]) == 0
    assert (repo / "value.txt").read_text() == "42"
    assert (tmp_path / "run" / RUN_VENVS_DIR / RUN_VENV).is_dir()


def test_bootstrap_failure_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(venv_dir: Path, repo_path: Path) -> Path:
        raise subprocess.CalledProcessError(1, "uv")

    monkeypatch.setattr(worker, "ensure_venv", broken)
    assert not worker.bootstrap(tmp_path, "abc", tmp_path)


def test_supervised_flag_runs_in_this_process(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, PASSING)
    assert worker.main([WORKER_FLAG_SUPERVISED, str(repo), "abc", str(tmp_path / "run")]) == 0
    assert not (tmp_path / "run" / RUN_VENVS_DIR / RUN_VENV).exists()


def test_job_log_contains_the_preparation_steps(tmp_path: Path, demo_wheel: Path) -> None:
    source = tmp_path / "source"
    commit = make_repo(source, DEPENDENT)
    (source / VENV_REQUIREMENTS_FILE).write_text(f"{demo_wheel}\n")
    subprocess.run([GIT_EXECUTABLE, "add", "-A"], cwd=source, check=True)
    subprocess.run(
        [GIT_EXECUTABLE, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "requirements"],
        cwd=source,
        check=True,
    )
    commit = subprocess.run(
        [GIT_EXECUTABLE, "rev-parse", "HEAD"], cwd=source, check=True, capture_output=True, text=True
    ).stdout.strip()
    job = Job(RunnerConfig(name="r", url=str(source), branch="main"), commit)
    result = LocalExecutor(tmp_path / CONFIG_DEFAULT_BUILDS_DIR).run(job)
    log = result.log_path.read_text()
    assert result.success, log
    steps = [
        "cloning the repository",
        "Fetching from origin",
        f"Checking out commit {commit}",
        "Starting the pipeline worker",
        "Preparing the run environment",
        "installing packages from requirements.txt",
        "Starting the run",
        "Tree test: running",
    ]
    positions = [log.index(step) for step in steps]
    assert positions == sorted(positions), log
    assert str(source) not in log.split("cloning the repository", 1)[0]


def test_worker_environment_names_the_run_directory(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    environment = worker._venv_environment(run_dir / RUN_VENVS_DIR / RUN_VENV, run_dir)

    assert environment[COMMAND_RUN_DIR_ENV] == str(run_dir.resolve())
