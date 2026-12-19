"""The coordinator's list of active runners and the offers it makes to them."""

from typing import Any

import pytest

from pyci.constants import PRESENCE_ROUTE_OFFER, PRESENCE_ROUTE_RELEASE
from pyci.runner.members import Members, valid_listener

REPO = "repo-key"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Network:
    """Stands in for HTTP: records every POST and answers from `answers` (by runner name), None if unknown."""

    def __init__(self, answers: dict[str, dict[str, Any] | None] | None = None) -> None:
        self.answers = answers or {}
        self.posts: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, body: dict[str, str]) -> dict[str, Any] | None:
        self.posts.append((url, body))
        name = url.split("/runners/")[1].split("/")[0]
        return self.answers.get(name)


def accept(name: str) -> dict[str, dict[str, Any]]:
    return {name: {"accepted": True}}


def members_with(network: Network, clock: Clock | None = None) -> Members:
    members = Members(ttl=30.0, clock=clock or Clock(), post=network)
    members.announce("runner-02", "http://two:9000/", frozenset({"a", "b"}), REPO)
    members.announce("runner-03", "http://three:9000", frozenset({"a", "b", "c"}), REPO)
    members.announce("runner-04", "http://four:9000", frozenset({"a", "b"}), "another-repo")
    members.announce("runner-05", "http://five:9000", frozenset({"a"}), REPO)
    return members


def test_runners_that_stop_announcing_are_forgotten() -> None:
    clock = Clock()
    members = Members(ttl=30.0, clock=clock)
    members.announce("runner-01", "http://one:9000", frozenset(), REPO)
    clock.now = 29.0
    assert [m.name for m in members.active()] == ["runner-01"]
    members.announce("runner-01", "http://one:9000", frozenset(), REPO)  # announcing again renews it
    clock.now = 58.0
    assert [m.name for m in members.active()] == ["runner-01"]
    clock.now = 89.0
    assert members.active() == []


def test_a_runner_can_leave_and_unknown_ones_are_no_problem() -> None:
    members = members_with(Network())
    members.leave("runner-02")
    members.leave("nobody")
    assert sorted(m.name for m in members.active()) == ["runner-03", "runner-04", "runner-05"]


def test_only_other_runners_of_the_repo_with_all_the_tags_are_asked() -> None:
    network = Network({**accept("runner-02"), **accept("runner-03")})
    members = members_with(network)
    assert members.ask("abc", "x", ("a", "b"), REPO, requester="runner-02") == "runner-03"
    asked = [url for url, _ in network.posts if url.endswith(f"/{PRESENCE_ROUTE_OFFER}")]
    assert asked == ["http://three:9000/runners/runner-03/offer"]  # not the requester, other repo, or too few tags
    assert network.posts[0][1] == {"commit": "abc", "tree": "x", "tree_tags": "a,b"}


def test_the_first_runner_to_accept_gets_the_tree_and_the_others_are_released() -> None:
    network = Network({**accept("runner-02"), **accept("runner-03")})
    members = members_with(network)
    assert members.ask("abc", "x", ("a", "b"), REPO, requester="runner-01") == "runner-02"
    releases = [(url, body) for url, body in network.posts if url.endswith(f"/{PRESENCE_ROUTE_RELEASE}")]
    assert releases == [("http://three:9000/runners/runner-03/release", {"commit": "abc"})]


def test_nobody_is_found_when_all_decline_or_do_not_answer() -> None:
    network = Network({"runner-02": {"accepted": False, "reason": "busy"}, "runner-03": None})
    members = members_with(network)
    assert members.ask("abc", "x", ("a", "b"), REPO, requester="runner-01") is None
    assert not [url for url, _ in network.posts if url.endswith(PRESENCE_ROUTE_RELEASE)]


def test_nobody_is_asked_when_nobody_qualifies() -> None:
    network = Network()
    members = members_with(network)
    assert members.ask("abc", "x", ("a", "b", "gpu"), REPO, requester="runner-01") is None
    assert network.posts == []


def test_releasing_a_runner_that_is_gone_does_nothing() -> None:
    network = Network()
    members_with(network).release("nobody", "abc")
    assert network.posts == []


@pytest.mark.parametrize(
    ("url", "valid"),
    [
        ("http://runner:9000", True),
        ("https://runner.example/x", True),
        ("file:///etc/passwd", False),
        ("ftp://runner", False),
        ("http://", False),
        ("runner:9000", False),
    ],
)
def test_only_http_listeners_are_accepted(url: str, valid: bool) -> None:
    assert valid_listener(url) is valid
