import threading

from pyci.runner.config import Config, RunnerConfig
from pyci.runner.poller import Job, Poller


def make_poller(heads: list[str | None], jobs: list[Job]) -> Poller:
    runner = RunnerConfig("app", "url")
    iterator = iter(heads)
    return Poller(Config(runners=[runner]), jobs.append, lambda url, branch: next(iterator))


def test_new_commit_triggers_job_once() -> None:
    jobs: list[Job] = []
    poller = make_poller(["a", "a", "b"], jobs)
    assert [j.commit for j in poller.poll_once()] == ["a"]
    assert poller.poll_once() == []
    assert [j.commit for j in poller.poll_once()] == ["b"]
    poller.stop()
    assert [j.commit for j in jobs] == ["a", "b"]


def test_missing_branch_is_ignored() -> None:
    poller = make_poller([None], [])
    assert poller.poll_once() == []
    poller.stop()


def test_resolver_and_job_errors_do_not_kill_the_loop() -> None:
    def failing_resolver(url: str, branch: str) -> str:
        raise RuntimeError("network down")

    def failing_job(job: Job) -> None:
        raise RuntimeError("boom")

    runner = RunnerConfig("app", "url")
    poller = Poller(Config(runners=[runner]), failing_job, failing_resolver)
    assert poller.poll_once() == []
    poller.stop()

    poller = Poller(Config(runners=[runner]), failing_job, lambda u, b: "a")
    assert len(poller.poll_once()) == 1
    poller.stop()


def test_run_forever_stops_on_request() -> None:
    config = Config(check_interval=0.01, runners=[RunnerConfig("app", "url")])
    seen = threading.Event()
    poller = Poller(config, lambda job: seen.set(), lambda u, b: "a")
    thread = threading.Thread(target=poller.run_forever)
    thread.start()
    assert seen.wait(2)
    poller.stop()
    thread.join(2)
    assert not thread.is_alive()
