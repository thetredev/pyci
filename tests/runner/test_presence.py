"""Runners that are there for the fleet: announcements, offers and the slots they promise."""

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from pyci.constants import PRESENCE_ROUTE_OFFER, PRESENCE_ROUTE_RELEASE, PRESENCE_ROUTE_RUNNERS
from pyci.runner.config import Config, RunnerConfig
from pyci.runner.members import post_json
from pyci.runner.poller import Job, Poller
from pyci.runner.presence import Availability, Presence, Responder, make_listener, repo_key
from tests.runner.fleet import Coordinator


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# -- the repository key


def test_repo_key_ignores_credentials_but_not_the_branch() -> None:
    plain = repo_key("https://git.example/app.git", "main")
    assert repo_key("https://user:secret@git.example/app.git", "main") == plain
    assert repo_key("https://git.example/app.git", "dev") != plain
    assert repo_key("https://git.example/other.git", "main") != plain
    assert "secret" not in plain
    assert repo_key("/srv/git/app", "main") != repo_key("/srv/git/other", "main")  # local paths work too


# -- availability


def test_slots_are_counted_and_promised_per_commit() -> None:
    availability = Availability(2)
    assert availability.reserve("a")
    assert availability.reserve("a")  # the same commit asked twice: still one slot
    assert availability.reserve("b")
    assert not availability.reserve("c")  # both slots are promised
    availability.release("b")
    assert availability.reserve("c")


def test_a_started_run_uses_up_its_promise_and_counts_as_running() -> None:
    availability = Availability(1)
    assert availability.reserve("a")
    availability.started("a")  # the run that was promised begins: the slot is now a running run
    assert not availability.reserve("b")
    availability.finished()
    assert availability.reserve("b")


def test_a_promise_runs_out() -> None:
    clock = Clock()
    availability = Availability(1, ttl=60.0, clock=clock)
    assert availability.reserve("a")
    assert not availability.reserve("b")
    clock.now = 61.0
    assert availability.reserve("b")


# -- answering offers


def runner_config(tags: tuple[str, ...]) -> Config:
    return Config(runners=[RunnerConfig("runner-01", "u", tags=tags)])


def test_a_runner_accepts_when_it_has_the_tags_and_a_slot_and_wakes_its_poller() -> None:
    woken: list[bool] = []
    responder = Responder(runner_config(("a", "b")), Availability(1), lambda: woken.append(True))
    assert responder.offer("runner-01", "abc", ("a",)) == {"accepted": True}
    assert woken == [True]


@pytest.mark.parametrize(
    ("name", "tags", "reason"),
    [("nobody", ("a",), "unknown runner"), ("runner-01", ("a", "gpu"), "missing tags")],
)
def test_a_runner_declines_what_it_cannot_run(name: str, tags: tuple[str, ...], reason: str) -> None:
    woken: list[bool] = []
    responder = Responder(runner_config(("a",)), Availability(1), lambda: woken.append(True))
    assert responder.offer(name, "abc", tags) == {"accepted": False, "reason": reason}
    assert woken == []


def test_a_busy_runner_declines_and_a_released_slot_is_free_again() -> None:
    responder = Responder(runner_config(("a",)), Availability(1), lambda: None)
    assert responder.offer("runner-01", "abc", ())["accepted"]
    assert responder.offer("runner-01", "def", ()) == {"accepted": False, "reason": "busy"}
    responder.release("abc")
    assert responder.offer("runner-01", "def", ())["accepted"]


# -- the listener over HTTP


def serve_responder(responder: Responder):
    server = make_listener("127.0.0.1", 0, responder)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_address[1]}"


def stop(server, thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join()


def test_the_listener_answers_offers_and_releases() -> None:
    responder = Responder(runner_config(("a",)), Availability(1), lambda: None)
    server, thread, url = serve_responder(responder)
    try:
        offer = f"{url}/{PRESENCE_ROUTE_RUNNERS}/runner-01/{PRESENCE_ROUTE_OFFER}"
        assert post_json(offer, {"commit": "abc", "tree": "x", "tree_tags": "a"}) == {"accepted": True}
        busy = post_json(offer, {"commit": "def", "tree": "x", "tree_tags": "a"})
        assert busy == {"accepted": False, "reason": "busy"}
        assert post_json(f"{url}/{PRESENCE_ROUTE_RUNNERS}/runner-01/{PRESENCE_ROUTE_RELEASE}", {"commit": "abc"}) == {}
        assert post_json(offer, {"commit": "def", "tree": "x", "tree_tags": "a"}) == {"accepted": True}
    finally:
        stop(server, thread)


@pytest.mark.parametrize("path", ["/", "/runners/runner-01", "/other/runner-01/offer", "/runners/runner-01/nope"])
def test_the_listener_refuses_other_requests(path: str) -> None:
    server, thread, url = serve_responder(Responder(runner_config(()), Availability(1), lambda: None))
    try:
        with pytest.raises(OSError, match="HTTP Error 4"):
            urllib.request.urlopen(urllib.request.Request(url + path, data=b"{}", method="POST"))
    finally:
        stop(server, thread)


def test_the_listener_refuses_a_body_that_is_not_json() -> None:
    server, thread, url = serve_responder(Responder(runner_config(()), Availability(1), lambda: None))
    try:
        request = urllib.request.Request(f"{url}/runners/runner-01/offer", data=b"nope", method="POST")
        with pytest.raises(OSError, match="HTTP Error 400"):
            urllib.request.urlopen(request)
    finally:
        stop(server, thread)


def test_post_json_gives_none_when_nobody_answers() -> None:
    assert post_json("http://127.0.0.1:1/x", {}) is None


# -- announcing to the coordinator


def presence_config(coordinator: Coordinator, advertise: str | None = None) -> Config:
    runners = [RunnerConfig("runner-01", "u", tags=("a", "b")), RunnerConfig("runner-02", "u", tags=("a",))]
    return Config(runners=runners, coordinator=coordinator.url, listen="127.0.0.1:0", advertise=advertise)


def test_a_process_announces_all_its_runners_and_leaves_when_stopped(coordinator: Coordinator) -> None:
    presence = Presence(presence_config(coordinator), Availability(1), lambda: None, interval=3600)
    presence.start()
    try:
        presence.announce()
        members = {member.name: member for member in coordinator.members.active()}
        assert sorted(members) == ["runner-01", "runner-02"]
        assert members["runner-01"].tags == {"a", "b"}
        assert members["runner-01"].url == presence.url
        assert members["runner-01"].repo == repo_key("u", "main")
    finally:
        presence.stop()
    assert coordinator.members.active() == []


def test_the_advertised_url_is_what_the_coordinator_gets(coordinator: Coordinator) -> None:
    config = presence_config(coordinator, "http://runner.example:9000/")
    presence = Presence(config, Availability(1), lambda: None, interval=3600)
    try:
        assert presence.url == "http://runner.example:9000"
    finally:
        presence._server.server_close()


def test_an_unreachable_coordinator_does_not_stop_a_runner(caplog: pytest.LogCaptureFixture) -> None:
    config = Config(runners=[RunnerConfig("runner-01", "u")], coordinator="http://127.0.0.1:1", listen="127.0.0.1:0")
    presence = Presence(config, Availability(1), lambda: None, interval=3600)
    try:
        presence.announce()
    finally:
        presence.stop()
    assert "Could not reach the coordinator" in caplog.text


# -- the poller


def test_the_poller_counts_runs_and_can_be_woken(tmp_path: Path) -> None:
    availability = Availability(1)
    heads = iter(["c1", "c2"])
    polled = threading.Event()
    ran: list[str] = []

    def resolve(url: str, branch: str) -> str:
        polled.set()
        return next(heads)

    config = Config(runners=[RunnerConfig("app", "u")], check_interval=3600)
    poller = Poller(config, lambda job: ran.append(job.commit), resolve, availability)
    thread = threading.Thread(target=poller.run_forever)
    thread.start()
    assert polled.wait(10)  # the first poll
    polled.clear()
    poller.wake()  # not 3600 seconds: now
    assert polled.wait(10)
    poller.stop()
    thread.join(10)
    assert ran == ["c1", "c2"]
    assert availability.reserve("any")  # both runs are over: the slot is free


def test_a_started_run_takes_the_promised_slot(tmp_path: Path) -> None:
    availability = Availability(1)
    assert availability.reserve("c1")
    poller = Poller(
        Config(runners=[RunnerConfig("app", "u")]), lambda job: None, lambda url, branch: "c1", availability
    )
    poller.poll_once()
    poller.stop()
    assert availability.reserve("c2")  # the promise for c1 was used up by the run, which is over now


def test_job_is_a_value() -> None:
    assert Job(RunnerConfig("a", "u"), "c") == Job(RunnerConfig("a", "u"), "c")
    assert json.dumps({"x": 1})
