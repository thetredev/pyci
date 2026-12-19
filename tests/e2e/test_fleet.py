"""A fleet of runner containers around a coordinator, working on the test pipeline of `tests/e2e/repo/ci.py`.

`build` needs the tag docker-01, `test` (which needs `build`) docker-02: runner-01 has the first, runner-02 the second
and runner-03 both. runner-03 only looks for commits once an hour, so it only ever starts a run when the coordinator
offers it a job tree, which makes the outcome of these tests deterministic.
"""

import subprocess

from tests.e2e.stack import JOBS, Stack, compose, eventually, published_port


def test_the_runners_announce_their_tags_to_the_coordinator(stack: Stack) -> None:
    assert stack.runners() == {
        "runner-01": ["docker-01"],
        "runner-02": ["docker-02"],
        "runner-03": ["docker-01", "docker-02"],
    }


def test_the_repository_comes_from_the_env_file(stack: Stack) -> None:
    config = compose("exec", "-T", "runner-01", "cat", "/etc/pyci/config.toml")
    assert 'url = "git://repo/pipeline.git"' in config  # PYCI_REPO_URL of e2e/runner.env
    assert 'branch = "main"' in config
    assert 'coordinator = "http://pyci:8080"' in config
    assert 'name = "runner-01"' in config  # but the name is the service's own
    assert 'tags = ["docker-01"]' in config
    assert 'executor = "docker"' in config  # jobs with an image run in containers


def test_a_tree_goes_to_the_runner_that_has_all_its_tags(stack: Stack) -> None:
    commit = stack.push_commit()
    run = stack.run_of(commit)
    assert {job: status["state"] for job, status in run.items()} == dict.fromkeys(JOBS, "success")
    # runner-01 got the first claim, lacks docker-02, and the coordinator offered the tree to runner-03, which
    # accepted although it was not looking for commits: it ran both jobs itself
    assert run["build"]["runner"] == run["test"]["runner"] == "runner-03"
    assert not stack.has_artifact("runner-03", commit, "build", "build.zip")  # one runner: files stay local


def test_a_tree_is_split_when_no_runner_has_all_its_tags(stack: Stack) -> None:
    compose("stop", "runner-03")
    try:
        eventually("runner-03 to leave", lambda: True if "runner-03" not in stack.runners() else None)
        commit = stack.push_commit()
        run = stack.run_of(commit)
        assert {job: status["state"] for job, status in run.items()} == dict.fromkeys(JOBS, "success")
        assert run["build"]["runner"] == "runner-01"
        assert run["test"]["runner"] == "runner-02"
        # two runners: `test` got `build`'s file through the coordinator
        assert stack.has_artifact("runner-01", commit, "build", "build.zip")
    finally:
        compose("start", "runner-03")
        stack.wait_for_runners({"runner-03"})


def test_jobs_with_an_image_run_in_containers_that_share_a_volume(stack: Stack) -> None:
    commit = stack.push_commit()
    run = stack.run_of(commit)
    # the jobs check where they run and what they share themselves (see tests/e2e/repo/ci.py): they only succeed
    # in a container of their image, with the files of the job before it
    assert run["image_first"]["state"] == "success"
    assert run["image_second"]["state"] == "success"
    assert run["image_first"]["runner"] == run["image_second"]["runner"]  # one tree, one runner, one volume
    log = stack.job_log(run["image_first"]["runner"], commit)
    assert "Job image_first runs in a container of python:3.15-slim (docker)" in log
    assert "Job image_second runs in a container of python:3.15-alpine (docker)" in log
    assert "image_second saw the files of image_first" in log

    def removed() -> bool | None:
        volumes = subprocess.run(["docker", "volume", "ls", "--quiet"], capture_output=True, text=True, check=True)
        return True if commit not in volumes.stdout else None

    eventually("the volume of the tree to be removed", removed)


def test_no_job_log_has_a_traceback(stack: Stack) -> None:
    commit = stack.push_commit()
    run = stack.run_of(commit)
    for runner in {status["runner"] for status in run.values()}:
        log = stack.job_log(runner, commit)
        assert "Traceback" not in log, f"{runner}:\n{log}"


def logged(service: str, text: str) -> bool | None:
    return True if text in compose("logs", "--no-color", service, check=False) else None


def test_the_runners_survive_their_repository_going_away(stack: Stack) -> None:
    compose("stop", "repo")
    try:
        eventually("runner-01 to fail polling", lambda: logged("runner-01", "Polling runner-01 failed"))
    finally:
        compose("start", "repo")
    # the engine may publish the restarted server on another port
    stack.repo = f"git://127.0.0.1:{published_port('repo', 9418)}/pipeline.git"
    run = stack.run_of(stack.push_commit())
    assert {job: status["state"] for job, status in run.items()} == dict.fromkeys(JOBS, "success")


def test_the_fleet_survives_a_restart_of_the_coordinator(stack: Stack) -> None:
    compose("stop", "pyci")
    try:
        eventually("runner-01 to miss the coordinator", lambda: logged("runner-01", "Could not reach the coordinator"))
    finally:
        compose("up", "--detach", "--wait", "pyci")  # `start` does not wait for the coordinator to listen
    stack.coordinator = f"http://127.0.0.1:{published_port('pyci', 8080)}"
    # the coordinator keeps nothing in memory across a restart: the runners announce themselves again
    stack.wait_for_runners({"runner-01", "runner-02", "runner-03"})
    run = stack.run_of(stack.push_commit())
    assert {job: status["state"] for job, status in run.items()} == dict.fromkeys(JOBS, "success")
