"""Jobs that declare an image run in `docker run` / `podman run`; tested with a stand-in program on PATH.

The stand-in parses the `run` command line like the real program would, records it, and then runs the command it
was given on the host (with `python3` being this interpreter and the `pyci` volume found through PYTHONPATH), so the
worker's `--container-job` mode and the hand-over of files and artifacts are really exercised.
"""

import json
import logging
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import pyci
from pyci import Context, FileStore
from pyci.constants import (
    COMMAND_RUN_DIR_ENV,
    CONTAINER_PYCI_MOUNT,
    CONTAINER_PYTHON,
    CONTAINER_USERNS_PODMAN,
    ENV_CONTAINER_OPTIONS,
    ENV_CONTAINER_PYCI_DIR,
    ENV_COORDINATOR,
    ENV_EXECUTOR,
    ENV_RUNNER_NAME,
    ENV_TREE_DIR,
    ENV_VOLUMES,
    ENV_VOLUMES_SEPARATOR,
    EXECUTOR_DOCKER,
    EXECUTOR_LOCAL,
    EXECUTOR_PODMAN,
    RUN_FILES_DIR,
    RUN_REPO_DIR,
    WORKER_FLAG_CONTAINER_JOB,
    WORKER_FLAG_FILES,
    WORKER_FLAG_JOB_REPO,
    WORKER_MODULE,
)
from pyci.runner import worker
from pyci.runner.config import RunnerConfig
from pyci.runner.container import ContainerError, ContainerJobs, container_command, parse_volume
from pyci.runner.executors import EXECUTORS, JobResult, LocalExecutor
from pyci.runner.poller import Job
from tests.runner.fleet import Coordinator
from tests.runner.test_worker_executor import clean_registry, make_repo  # noqa: F401 - the fixture and the helper

FAKE_PROGRAM = f"""#!{sys.executable}
import json, os, sys

args = sys.argv[1:]
if args[0] == "volume":
    with open(os.environ["FAKE_CONTAINER_LOG"], "a") as log:
        log.write(json.dumps({{"volume": args[1:]}}) + "\\n")
    sys.exit(0)
assert args[0] == "run" and args[1] == "--rm", args
record = {{"program": os.path.basename(sys.argv[0]), "volumes": [], "env": {{}}, "flags": []}}
i = 2
while args[i].startswith("--"):
    flag = args[i]
    if flag in ("--volume", "--env", "--user", "--workdir"):
        value = args[i + 1]
        i += 2
        if flag == "--volume":
            record["volumes"].append(value)
        elif flag == "--env":
            key, _, val = value.partition("=")
            record["env"][key] = val
        else:
            record[flag[2:]] = value
    else:
        record["flags"].append(flag)
        i += 1
record["image"] = args[i]
command = args[i + 1:]
with open(os.environ["FAKE_CONTAINER_LOG"], "a") as log:
    log.write(json.dumps(record) + "\\n")
if command[0] != "python3":  # e.g. the chown that hands a new volume to the runner's user
    sys.exit(0)
if os.environ.get("FAKE_CONTAINER_EXIT"):
    sys.exit(int(os.environ["FAKE_CONTAINER_EXIT"]))
# "inside the container": python3 is this interpreter, and the pyci volume is what PYTHONPATH names
shim = os.path.join(os.environ["FAKE_CONTAINER_LOG"] + ".pyci-path")
os.makedirs(shim, exist_ok=True)
source = [v.split(":")[0] for v in record["volumes"] if v.split(":")[1].startswith("{CONTAINER_PYCI_MOUNT}")][0]
try:
    os.symlink(source, os.path.join(shim, "pyci"))
except FileExistsError:  # another container of a parallel tree made it
    pass
env = dict(os.environ, **record["env"])
env["PYTHONPATH"] = shim
env.pop("PYCI_COORDINATOR", None)
command[0] = sys.executable
os.chdir(record["workdir"])
os.execvpe(command[0], command, env)
"""


@pytest.fixture
def fake_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Put `docker` and `podman` stand-ins on PATH; returns the list of recorded `run` invocations."""
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    for program in (EXECUTOR_DOCKER, EXECUTOR_PODMAN):
        path = bin_dir / program
        path.write_text(FAKE_PROGRAM)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "container.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_CONTAINER_LOG", str(log))
    monkeypatch.delenv("FAKE_CONTAINER_EXIT", raising=False)

    def runs() -> list[dict]:
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return runs


def context_for(tmp_path: Path) -> Context:
    repo = tmp_path / "run" / RUN_REPO_DIR
    repo.mkdir(parents=True)
    store = tmp_path / "run" / RUN_FILES_DIR / "tree-x"
    store.mkdir(parents=True)
    return Context(repo_path=repo, commit="abc", file_store=FileStore(store))


# -- the command line


def test_docker_command_runs_the_worker_on_the_run_directory(tmp_path: Path) -> None:
    context = context_for(tmp_path)
    run_dir = tmp_path / "run"
    command = container_command(EXECUTOR_DOCKER, "alpine:3.25", "x", context, context.repo_path, "abc", run_dir)
    assert command[:3] == [EXECUTOR_DOCKER, "run", "--rm"]
    assert command[command.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    assert CONTAINER_USERNS_PODMAN not in command
    volumes = [command[i + 1] for i, part in enumerate(command) if part == "--volume"]
    assert f"{run_dir.resolve()}:{run_dir.resolve()}" in volumes  # the run directory, at the same path
    assert f"{Path(pyci.__file__).resolve().parent}:{CONTAINER_PYCI_MOUNT}/pyci:ro" in volumes
    assert len(volumes) == 2  # the checkout and the store are inside the run directory
    assert command[command.index("--workdir") + 1] == str(context.repo_path.resolve())
    environment = [command[i + 1] for i, part in enumerate(command) if part == "--env"]
    assert f"{COMMAND_RUN_DIR_ENV}={run_dir.resolve()}" in environment
    assert not any(ENV_COORDINATOR in entry for entry in environment)  # a container never claims jobs
    tail = command[command.index("alpine:3.25") :]
    assert tail[:5] == ["alpine:3.25", CONTAINER_PYTHON, "-m", WORKER_MODULE, WORKER_FLAG_CONTAINER_JOB]
    assert tail[5] == "x"
    assert tail[tail.index(WORKER_FLAG_JOB_REPO) + 1] == str(context.repo_path.resolve())
    assert tail[tail.index(WORKER_FLAG_FILES) + 1] == str(context.files.root.resolve())
    assert tail[-3:] == [str(context.repo_path.resolve()), "abc", str(run_dir.resolve())]


def test_podman_command_maps_the_user_instead_of_naming_one(tmp_path: Path) -> None:
    context = context_for(tmp_path)
    command = container_command(EXECUTOR_PODMAN, "alpine", "x", context, context.repo_path, "abc", tmp_path / "run")
    assert command[0] == EXECUTOR_PODMAN
    assert CONTAINER_USERNS_PODMAN in command
    assert "--user" not in command


def test_paths_outside_the_run_directory_are_mounted_too(tmp_path: Path) -> None:
    context = context_for(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    command = container_command(EXECUTOR_DOCKER, "alpine", "x", context, elsewhere, "abc", tmp_path / "run")
    volumes = [command[i + 1] for i, part in enumerate(command) if part == "--volume"]
    assert f"{elsewhere.resolve()}:{elsewhere.resolve()}" in volumes


# -- running it


def test_a_container_that_fails_raises(tmp_path: Path, fake_program, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CONTAINER_EXIT", "3")
    context = context_for(tmp_path)
    run = ContainerJobs(EXECUTOR_DOCKER, "app", context.repo_path, "abc", tmp_path / "run")
    with pytest.raises(ContainerError, match=r"container of job 'x' \(alpine\) exited with status 3"):
        run(context, "x", "alpine", "x", True)
    assert fake_program()[0]["image"] == "alpine"


def test_a_missing_program_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    context = context_for(tmp_path)
    run = ContainerJobs(EXECUTOR_DOCKER, "app", context.repo_path, "abc", tmp_path / "run")
    with pytest.raises(ContainerError, match="cannot run 'docker' for job 'x'"):
        run(context, "x", "alpine", "x", True)


def test_executors_docker_and_podman_are_known() -> None:
    assert EXECUTORS[EXECUTOR_DOCKER] is EXECUTORS[EXECUTOR_PODMAN] is EXECUTORS[EXECUTOR_LOCAL]


# -- whole runs

PIPELINE = """
import pyci

@pyci.job
def prepare(ctx):
    (ctx.repo_path / "prepare.txt").write_text("on the host")
    with ctx.files.open("from-host.txt", "w") as f:
        f.write("hello")

@pyci.job.image("alpine:3.25")
@pyci.job.needs(prepare)
def inside(ctx):
    import os
    with ctx.files.open("from-host.txt") as f:
        seen = f.read()
    (ctx.repo_path / "inside.txt").write_text(f"{seen} {os.environ['PYCI_RUN_DIR'] == str(ctx.repo_path.parent)}")
    with ctx.files.open("from-container.txt", "w") as f:
        f.write("done")

@pyci.job.needs(inside)
def after(ctx):
    with ctx.files.open("from-container.txt") as f:
        (ctx.repo_path / "after.txt").write_text(f.read())
"""


def run_pipeline(tmp_path: Path, source: str, executor: str) -> tuple[str, JobResult]:
    origin = tmp_path / "origin"
    commit = make_repo(origin, source)
    runner = RunnerConfig("app", str(origin), executor=executor)
    return commit, LocalExecutor(tmp_path / "builds").run(Job(runner, commit))


@pytest.mark.parametrize("program", [EXECUTOR_DOCKER, EXECUTOR_PODMAN])
def test_only_the_job_with_an_image_runs_in_a_container(tmp_path: Path, fake_program, program: str) -> None:
    commit, result = run_pipeline(tmp_path, PIPELINE, program)
    log = result.log_path.read_text()
    assert result.success, log
    repo = tmp_path / "builds" / "app" / commit / RUN_REPO_DIR
    assert (repo / "prepare.txt").read_text() == "on the host"
    assert (repo / "inside.txt").read_text() == "hello True"  # saw the host job's file, own run directory
    assert (repo / "after.txt").read_text() == "done"  # the host job after it saw the container's file
    runs = fake_program()
    assert [(r["program"], r["image"]) for r in runs] == [(program, "alpine:3.25")]  # one container, for one job
    assert "Job inside runs in a container of alpine:3.25" in log
    assert "Job prepare runs in a container" not in log


def test_a_failing_job_in_a_container_fails_the_run(tmp_path: Path, fake_program) -> None:
    broken = 'raise RuntimeError("inside broke")\n    (ctx.repo_path / "inside.txt")'
    source = PIPELINE.replace('(ctx.repo_path / "inside.txt")', broken)
    commit, result = run_pipeline(tmp_path, source, EXECUTOR_DOCKER)
    log = result.log_path.read_text()
    assert not result.success
    assert "inside broke" in log
    assert "exited with status 1" in log
    assert not (tmp_path / "builds" / "app" / commit / RUN_REPO_DIR / "after.txt").exists()


def test_the_local_executor_refuses_jobs_with_an_image(tmp_path: Path, fake_program) -> None:
    _, result = run_pipeline(tmp_path, PIPELINE, EXECUTOR_LOCAL)
    assert not result.success
    assert "asks for the image 'alpine:3.25', but this runner's executor is not docker or podman" in (
        result.log_path.read_text()
    )
    assert fake_program() == []


ARTIFACTS = """
import pyci

@pyci.job.tags(*TAGS_X).artifacts({"abc.zip": ["abc.txt"]})
def x(ctx):
    with ctx.files.open("abc.txt", "w") as f:
        f.write("test")

@pyci.job.image("alpine").tags(*TAGS_Y).artifacts({"out.zip": ["out.txt"]})
@pyci.job.needs(x).artifacts({"abc.zip": ["abc.txt"]})
def y(ctx):
    with ctx.files.open("abc.txt") as f:
        text = f.read()
    with ctx.files.open("out.txt", "w") as f:
        f.write(text + "!")
    (ctx.repo_path / "y.txt").write_text(text)
"""


def test_a_tree_on_one_runner_shares_its_files_without_artifact_transfers(tmp_path: Path, fake_program) -> None:
    source = ARTIFACTS.replace("*TAGS_X", "").replace("*TAGS_Y", "")
    commit, result = run_pipeline(tmp_path, source, EXECUTOR_DOCKER)
    assert result.success, result.log_path.read_text()  # artifacts work without a coordinator: it is all local
    assert (tmp_path / "builds" / "app" / commit / RUN_REPO_DIR / "y.txt").read_text() == "test"
    assert len(fake_program()) == 1


def test_a_tree_on_one_runner_with_a_coordinator_uploads_nothing(
    tmp_path: Path, fake_program, coordinator: Coordinator
) -> None:
    origin = tmp_path / "origin"
    commit = make_repo(origin, ARTIFACTS.replace("*TAGS_X", "").replace("*TAGS_Y", ""))
    runner = RunnerConfig("app", str(origin), executor=EXECUTOR_DOCKER)
    result = LocalExecutor(tmp_path / "builds", coordinator.url).run(Job(runner, commit))
    assert result.success, result.log_path.read_text()
    assert list(coordinator.data_dir.rglob("*.zip")) == []  # the whole tree ran here: stored locally only


def test_a_tree_split_over_runners_moves_artifacts_around_the_container(
    tmp_path: Path, fake_program, coordinator: Coordinator
) -> None:
    origin = tmp_path / "origin"
    source = ARTIFACTS.replace("*TAGS_X", '"a"').replace("*TAGS_Y", '"b"')
    commit = make_repo(origin, source)
    results: dict[str, JobResult] = {}

    def run(name: str, tag: str) -> None:
        runner = RunnerConfig(name, str(origin), executor=EXECUTOR_DOCKER, tags=(tag,))
        results[name] = LocalExecutor(tmp_path / "builds", coordinator.url).run(Job(runner, commit))

    threads = [threading.Thread(target=run, args=args) for args in (("runner-a", "a"), ("runner-b", "b"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert all(result.success for result in results.values()), {n: r.log_path.read_text() for n, r in results.items()}
    stored = coordinator.data_dir / "runner-a" / commit / RUN_FILES_DIR
    assert sorted(path.name for path in stored.rglob("*.zip")) == ["abc.zip"]  # x's upload, y's download
    assert (tmp_path / "builds" / "runner-b" / commit / RUN_REPO_DIR / "y.txt").read_text() == "test"
    assert sorted(path.name for path in coordinator.data_dir.rglob("*.zip")) == ["abc.zip", "out.zip"]
    assert len([run for run in fake_program() if "image" in run]) == 1  # y, on runner-b only


# -- volumes


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("/builds", (None, "/builds", None)),
        ("my_nfs_volume:/builds", ("my_nfs_volume", "/builds", None)),
        ("/host/dir:/builds:ro", ("/host/dir", "/builds", "ro")),
    ],
)
def test_volume_specs_are_parsed_and_anonymous_ones_have_no_source(spec: str, expected: tuple) -> None:
    volume = parse_volume(spec)
    assert (volume.source, volume.target, volume.options) == expected
    assert volume.anonymous is (expected[0] is None)


@pytest.mark.parametrize("spec", ["", "builds", "a:b:c:d", "name:", ":/builds", "name:relative"])
def test_bad_volume_specs_are_refused(spec: str) -> None:
    with pytest.raises(ValueError, match="volume"):
        parse_volume(spec)


VOLUME_PIPELINE = """
import pyci

@pyci.job.image("alpine")
def first(ctx):
    assert ctx.tree_dir is not None
    (ctx.tree_dir / "shared.txt").write_text("from the first container")

@pyci.job.image("debian")
@pyci.job.needs(first)
def second(ctx):
    (ctx.repo_path / "seen.txt").write_text((ctx.tree_dir / "shared.txt").read_text())

@pyci.job.image("busybox")
def alone(ctx):
    (ctx.repo_path / "alone.txt").write_text(str(ctx.tree_dir))
"""


def run_with_volumes(tmp_path: Path, source: str, volumes: tuple[str, ...], executor: str = EXECUTOR_DOCKER):
    origin = tmp_path / "origin"
    commit = make_repo(origin, source)
    runner = RunnerConfig("app", str(origin), executor=executor, volumes=volumes)
    return commit, LocalExecutor(tmp_path / "builds").run(Job(runner, commit))


def test_jobs_of_a_tree_share_an_anonymous_volume_that_is_removed_afterwards(tmp_path: Path, fake_program) -> None:
    target = str(tmp_path / "builds-volume")
    commit, result = run_with_volumes(tmp_path, VOLUME_PIPELINE, (target,))
    assert result.success, result.log_path.read_text()
    repo = tmp_path / "builds" / "app" / commit / RUN_REPO_DIR
    assert (repo / "seen.txt").read_text() == "from the first container"  # each job had its own container
    assert (repo / "alone.txt").read_text() == f"{target}/app/{commit}/tree-alone"  # the path is per tree
    runs = fake_program()
    images = [run["image"] for run in runs if "image" in run]
    assert sorted(images) == ["alpine", "alpine", "busybox", "busybox", "debian"]  # 3 jobs, a chown on each new volume
    jobs = [run for run in runs if "image" in run and run.get("env", {}).get("PYCI_TREE_DIR")]
    first = next(run for run in jobs if run["image"] == "alpine")
    second = next(run for run in jobs if run["image"] == "debian")
    name = f"pyci-app-{commit}-first-0"
    assert f"{name}:{target}" in first["volumes"] and f"{name}:{target}" in second["volumes"]  # same volume
    other = next(run for run in jobs if run["image"] == "busybox")
    assert f"pyci-app-{commit}-alone-0:{target}" in other["volumes"]  # another tree: another volume
    removed = sorted(run["volume"][-1] for run in runs if "volume" in run)
    assert removed == sorted([name, f"pyci-app-{commit}-alone-0"])
    assert all(run["volume"][:2] == ["rm", "--force"] for run in runs if "volume" in run)
    assert any(run.get("user") == "0:0" for run in runs)  # the new volume was handed to the runner's user


def test_a_named_volume_is_mounted_as_given_and_never_removed(tmp_path: Path, fake_program) -> None:
    target = str(tmp_path / "nfs")
    commit, result = run_with_volumes(tmp_path, VOLUME_PIPELINE, (f"my_nfs_volume:{target}:ro",))
    assert result.success, result.log_path.read_text()
    runs = fake_program()
    assert not any("volume" in run for run in runs)  # nothing created, nothing removed, no chown
    assert all(f"my_nfs_volume:{target}:ro" in run["volumes"] for run in runs)
    assert (tmp_path / "builds" / "app" / commit / RUN_REPO_DIR / "seen.txt").exists()


def test_podman_volumes_need_no_ownership_hand_over(tmp_path: Path, fake_program) -> None:
    _, result = run_with_volumes(tmp_path, VOLUME_PIPELINE, (str(tmp_path / "v"),), EXECUTOR_PODMAN)
    assert result.success, result.log_path.read_text()
    assert not any(run.get("user") == "0:0" for run in fake_program())


def test_a_tree_split_over_runners_gets_no_anonymous_volume(tmp_path: Path, fake_program) -> None:
    origin = tmp_path / "origin"
    context = context_for(tmp_path)
    jobs = ContainerJobs(EXECUTOR_DOCKER, "app", origin, "abc", tmp_path / "run", ["/builds", "nfs:/shared"])
    mounts, tree_dir = jobs._mounts("x", False, "alpine")
    assert mounts == ["nfs:/shared"]  # the persistent one may well be shared across runners; the anonymous one is not
    assert tree_dir is None  # but nothing promises that the jobs of this tree see each other's files
    assert context.tree_dir is None


def test_a_failing_chown_names_the_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Failed:
        returncode = 1

    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: Failed())
    context = context_for(tmp_path)
    run = ContainerJobs(EXECUTOR_DOCKER, "app", context.repo_path, "abc", tmp_path / "run", ["/builds"])
    with pytest.raises(ContainerError, match="could not prepare the volume 'pyci-app-abc-x-0'"):
        run(context, "j", "scratch", "x", True)


def test_a_volume_that_cannot_be_removed_is_only_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Result:
        returncode = 0

    class Failed:
        returncode = 1

    context = context_for(tmp_path)
    run = ContainerJobs(EXECUTOR_DOCKER, "app", context.repo_path, "abc", tmp_path / "run", ["/builds"])
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: Result())
    run(context, "j", "alpine", "x", True)
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: Failed())
    with caplog.at_level(logging.WARNING):
        run.cleanup()
    assert "Could not remove the volume pyci-app-abc-x-0" in caplog.text


# -- the worker's container mode


def test_container_mode_calls_only_the_named_job(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(
        repo,
        "import pyci\n\n@pyci.job\ndef a(ctx):\n    (ctx.repo_path / 'a').touch()\n\n"
        "@pyci.job\ndef b(ctx):\n    (ctx.repo_path / 'b').touch()\n",
    )
    store = tmp_path / "store"
    store.mkdir()
    assert worker.run_container_job(repo, "abc", "b", repo, store)
    assert (repo / "b").exists()
    assert not (repo / "a").exists()


def test_container_mode_reports_failures(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, "import pyci\n\n@pyci.job\ndef a(ctx):\n    raise RuntimeError\n")
    store = tmp_path / "store"
    store.mkdir()
    assert not worker.run_container_job(repo, "abc", "a", repo, store)
    assert not worker.run_container_job(repo, "abc", "missing", repo, store)
    assert not worker.run_container_job(tmp_path / "no-repo", "abc", "a", repo, store)


def test_worker_main_container_mode(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, "import pyci\n\n@pyci.job\ndef a(ctx):\n    (ctx.repo_path / 'a').touch()\n")
    store = tmp_path / "store"
    store.mkdir()
    argv = [WORKER_FLAG_CONTAINER_JOB, "a", WORKER_FLAG_JOB_REPO, str(repo), WORKER_FLAG_FILES, str(store)]
    assert worker.main([*argv, str(repo), "abc", str(tmp_path)]) == 0
    assert (repo / "a").exists()


def test_a_container_that_succeeds_returns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    class Finished:
        returncode = 0

    monkeypatch.setattr(subprocess, "run", lambda command: seen.append(command) or Finished())
    context = context_for(tmp_path)
    ContainerJobs(EXECUTOR_PODMAN, "app", context.repo_path, "abc", tmp_path / "run")(context, "x", "alpine", "x", True)
    assert seen[0][:2] == [EXECUTOR_PODMAN, "run"]


def test_an_anonymous_volume_is_prepared_once_per_tree(tmp_path: Path, fake_program) -> None:
    jobs = ContainerJobs(EXECUTOR_DOCKER, "app", tmp_path, "abc", tmp_path / "run", ["/builds"])
    jobs._mounts("x", True, "alpine")
    jobs._mounts("x", True, "debian")  # the same tree: the same volume, not prepared again
    jobs._mounts("y", True, "alpine")  # another tree: another volume
    assert [run["image"] for run in fake_program()] == ["alpine", "alpine"]


def test_podman_makes_no_ownership_hand_over_for_a_new_volume(tmp_path: Path, fake_program) -> None:
    jobs = ContainerJobs(EXECUTOR_PODMAN, "app", tmp_path, "abc", tmp_path / "run", ["/builds"])
    mounts, tree_dir = jobs._mounts("x", True, "alpine")
    assert mounts == ["pyci-app-abc-x-0:/builds"]
    assert tree_dir == "/builds/app/abc/tree-x"
    assert fake_program() == []


def test_the_worker_builds_container_jobs_from_the_runner_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_EXECUTOR, raising=False)
    assert worker._container_jobs(tmp_path, "abc", tmp_path) is None  # not a container executor
    monkeypatch.setenv(ENV_EXECUTOR, EXECUTOR_PODMAN)
    monkeypatch.setenv(ENV_RUNNER_NAME, "app")
    monkeypatch.setenv(ENV_VOLUMES, ENV_VOLUMES_SEPARATOR.join(["/builds", "nfs:/shared"]))
    jobs = worker._container_jobs(tmp_path, "abc", tmp_path)
    assert jobs is not None
    assert [volume.target for volume in jobs._volumes] == ["/builds", "/shared"]


def test_a_container_job_makes_its_tree_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, "import pyci\n\n@pyci.job\ndef a(ctx):\n    (ctx.tree_dir / 'f').write_text('x')\n")
    store = tmp_path / "store"
    store.mkdir()
    tree = tmp_path / "volume" / "app" / "abc" / "tree-a"
    monkeypatch.setenv(ENV_TREE_DIR, str(tree))
    assert worker.run_container_job(repo, "abc", "a", repo, store)
    assert (tree / "f").read_text() == "x"  # created by the first job, kept for the next


def test_the_worker_cleans_up_volumes_after_a_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_program
) -> None:
    repo = tmp_path / "repo"
    make_repo(repo, "import pyci\n\n@pyci.job.image('alpine')\ndef a(ctx): ...\n")
    monkeypatch.setenv(ENV_EXECUTOR, EXECUTOR_DOCKER)
    monkeypatch.setenv(ENV_RUNNER_NAME, "app")
    monkeypatch.setenv(ENV_VOLUMES, str(tmp_path / "v"))
    assert worker.run_tree(repo, "abc", tmp_path / "run", ["a"])
    assert [run["volume"][-1] for run in fake_program() if "volume" in run] == ["pyci-app-abc-a-0"]


def test_the_pyci_mount_and_extra_options_can_be_given(tmp_path: Path) -> None:
    context = context_for(tmp_path)
    command = container_command(
        EXECUTOR_DOCKER,
        "alpine",
        "x",
        context,
        context.repo_path,
        "abc",
        tmp_path / "run",
        pyci_dir=Path("/shared/pyci"),
        options=["--security-opt", "label=disable"],
    )
    assert command[:5] == [EXECUTOR_DOCKER, "run", "--rm", "--security-opt", "label=disable"]
    volumes = [command[i + 1] for i, part in enumerate(command) if part == "--volume"]
    assert f"/shared/pyci:{CONTAINER_PYCI_MOUNT}/pyci:ro" in volumes  # a path the engine's host has, not this process's


def test_the_worker_reads_the_pyci_path_and_options_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_EXECUTOR, EXECUTOR_DOCKER)
    monkeypatch.setenv(ENV_CONTAINER_PYCI_DIR, "/shared/pyci")
    monkeypatch.setenv(ENV_CONTAINER_OPTIONS, "--security-opt\nlabel=disable\n")
    jobs = worker._container_jobs(tmp_path, "abc", tmp_path)
    assert jobs is not None
    assert jobs._pyci_dir == Path("/shared/pyci")
    assert jobs._options == ["--security-opt", "label=disable"]
