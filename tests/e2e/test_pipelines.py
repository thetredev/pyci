"""Pipelines other than the fleet's own (tests/e2e/pipelines/), and runners in other situations, on the E2E stack.

runner-01 and runner-02 run every commit; runner-03 only runs a tree that the coordinator offers it (see
test_fleet.py). Each test pushes its own commit and waits until the runners it looks at finished it.
"""

import os
import shutil
import subprocess
from pathlib import Path

from tests.e2e.stack import JOBS, PIPELINE, Stack, compose, eventually

POLLING = ("runner-01", "runner-02")  # the runners that look for new commits themselves

PYPROJECT = """\
[project]
name = "e2e-pipeline"
version = "0"
requires-python = ">=3.15"
dependencies = []

[tool.uv]
package = false
"""


def test_workspaces_hooks_files_and_conditional_needs(stack: Stack) -> None:
    commit = stack.push_pipeline("features")
    assert {runner: stack.outcome(runner, commit) for runner in POLLING} == dict.fromkeys(POLLING, "succeeded")
    run = stack.run_of(commit, ("prepare", "use", "empty", "untouched", "submodules", "report", "flaky", "recover"))
    assert run.pop("flaky")["state"] == "failed"  # handled by recover: the run succeeds anyway
    assert {job: status["state"] for job, status in run.items()} == dict.fromkeys(run, "success")
    assert stack.status(commit, "celebrate")["state"] == "unclaimed"  # skipped: flaky did not succeed
    assert not stack.status(commit, "celebrate")["run_failed"]
    log = stack.job_log(run["prepare"]["runner"], commit)
    assert "features started: git fetch depth 1, submodules none depth 1" in log
    assert "pyci.command stays in the run directory" in log
    assert "features finished: success" in log
    assert "the file store stays in its directory" in stack.job_log(run["use"]["runner"], commit)
    assert "recover handled the failure of flaky" in stack.job_log(run["recover"]["runner"], commit)


def test_a_failing_job_fails_the_run_on_every_runner(stack: Stack) -> None:
    commit = stack.push_pipeline("failing")
    assert {runner: stack.outcome(runner, commit) for runner in POLLING} == dict.fromkeys(POLLING, "failed")
    run = stack.run_of(commit, ("breaks", "broken_image"))
    assert run["breaks"]["state"] == run["broken_image"]["state"] == "failed"
    assert run["breaks"]["runner"] == "runner-03"  # the only runner with both tags of the tree
    after = stack.status(commit, "after")
    assert after["state"] == "unclaimed"  # nobody ran it: what it needs failed
    assert after["run_failed"]
    for runner in POLLING:
        log = stack.job_log(runner, commit)
        assert "failing finished: failed" in log
        if runner != run["broken_image"]["runner"]:
            assert "failed on another runner" in log
    assert "broken_image fails on purpose" in stack.job_log(run["broken_image"]["runner"], commit)


def test_runs_that_cannot_start_their_jobs(stack: Stack) -> None:
    commit = stack.push_pipeline("cycle")
    for runner in POLLING:
        assert stack.outcome(runner, commit) == "failed"
        log = stack.job_log(runner, commit)
        assert "dependency cycle" in log
        assert "cycle finished: failed" in log

    commit = stack.push_commit({"README.md": "no pipeline here\n"})
    for runner in POLLING:
        assert stack.outcome(runner, commit) == "failed"
        assert "ci.py not found" in stack.job_log(runner, commit)

    commit = stack.push_commit({"ci.py": PIPELINE.read_text(), "pyproject.toml": "[project\n"})
    for runner in POLLING:
        assert stack.outcome(runner, commit) == "failed"
        assert "Could not prepare the run environment" in stack.job_log(runner, commit)

    commit = stack.push_pipeline("hooks_only")
    for runner in POLLING:
        assert stack.outcome(runner, commit) == "succeeded"
        log = stack.job_log(runner, commit)
        assert "hooks_only started, status not known yet" in log
        assert "hooks_only finished: success" in log


def test_the_project_dependencies_are_installed_into_the_venvs(stack: Stack) -> None:
    files = {"ci.py": PIPELINE.read_text(), "pyproject.toml": PYPROJECT, "requirements.txt": "# nothing to install\n"}
    commit = stack.push_commit(files)
    assert {runner: stack.outcome(runner, commit) for runner in POLLING} == dict.fromkeys(POLLING, "succeeded")
    log = stack.job_log("runner-01", commit)
    assert "syncing the project's dependencies (uv sync)" in log
    assert "installing packages from requirements.txt (uv pip install)" in log


def test_a_restarted_runner_runs_the_newest_commit_again_in_its_venvs_and_workspaces(stack: Stack) -> None:
    commit = stack.push_pipeline("features")
    assert {runner: stack.outcome(runner, commit) for runner in POLLING} == dict.fromkeys(POLLING, "succeeded")
    compose("restart", "runner-02")
    try:
        finished = f"Job runner-02@{commit} succeeded"
        eventually(
            "runner-02 to run the commit again",
            lambda: True if compose("logs", "--no-color", "runner-02", check=False).count(finished) >= 2 else None,
        )
        assert "reusing the existing venv" in stack.job_log("runner-02", commit)
    finally:
        stack.wait_for_runners({"runner-02"})


def run_lone_runner(stack: Stack, commit: str, *settings: str) -> tuple[str, str]:
    """Run `commit` on a runner of the runner image without a coordinator; returns its outcome and job log.

    `settings` are more `NAME=value` environment variables of the runner (see e2e/render_config.py).
    """
    stack.run_of(commit)  # the fleet is done with it
    container = "pyci-e2e-lone-runner"
    builds = os.environ["PYCI_E2E_BUILDS"]
    environment = [
        "PYCI_COORDINATOR_URL=",  # no fleet
        "RUNNER_NAME=runner-lone",
        f"PYCI_CONTAINER_PYCI_DIR={builds}/.pyci-runner-lone/pyci",
        *settings,
    ]
    options = [f"--env={item}" for item in environment]
    compose("run", "--detach", "--no-deps", "--name", container, *options, "runner-01")
    try:
        outcome = stack.outcome("runner-lone", commit, container=container)
    finally:
        subprocess.run(["docker", "stop", container], capture_output=True, check=False)
        subprocess.run(["docker", "rm", "--force", container], capture_output=True, check=False)
    log = stack.job_log("runner-lone", commit)
    shutil.rmtree(Path(builds) / "runner-lone", ignore_errors=True)  # the next lone runner starts afresh
    return outcome, log


def test_a_lone_runner_runs_the_whole_pipeline_itself(stack: Stack) -> None:
    shared = Path(os.environ["PYCI_E2E_BUILDS"]) / ".lone-shared"
    shared.mkdir(exist_ok=True)
    volumes = f"RUNNER_VOLUMES=/builds,{shared}:/shared"  # an anonymous volume per tree, and a directory of this host
    outcome, log = run_lone_runner(stack, stack.push_commit(), "RUNNER_TAGS=docker-01,docker-02", volumes)
    assert outcome == "succeeded"
    for job in JOBS:
        assert f"Job {job} finished: success" in log
    assert "runs on another runner" not in log
    assert "Job image_second runs in a container" in log


def test_a_lone_runner_fails_the_jobs_it_cannot_run(stack: Stack) -> None:
    outcome, log = run_lone_runner(
        stack, stack.push_commit(), "RUNNER_TAGS=docker-01", "RUNNER_EXECUTOR=local", "RUNNER_VOLUMES="
    )
    assert outcome == "failed"
    assert "Job build finished: success" in log
    assert "job 'test' needs the tags ['docker-02'], this runner has ['docker-01']" in log
    assert "asks for the image 'python:3.15-slim', but this runner's executor is not docker or podman" in log
