"""The HTTP endpoints of the E2E stack answer malformed requests with errors, and the runner image's other command.

The coordinator is published on this host; the runners' listeners are only reachable inside the stack's network, so
those requests come from the coordinator's container.
"""

import http.client
import json
import socket
from urllib.parse import urlsplit

import pytest

from tests.e2e.stack import Stack, compose

COMMIT = "0" * 40
ARTIFACT = f"artifacts/runner-01/{COMMIT}/files/tree-build"


def request(stack: Stack, method: str, path: str, body: bytes | None = None, **headers: str) -> int:
    address = urlsplit(stack.coordinator)
    connection = http.client.HTTPConnection(address.hostname or "", address.port, timeout=10)
    try:
        connection.request(method, f"/{path}", body=body, headers=headers)
        return connection.getresponse().status
    finally:
        connection.close()


def as_json(value: object) -> bytes:
    return json.dumps(value).encode()


@pytest.mark.parametrize(
    ("method", "path", "body", "status"),
    [
        ("POST", "claims", b"x" * (64 * 1024 + 1), 413),
        ("POST", "claims", b"not json", 400),
        ("POST", "claims", as_json(["a", "list"]), 400),
        ("POST", "claims", as_json({"commit": COMMIT, "job": "not a name", "runner": "runner-01"}), 400),
        ("POST", "claims", as_json({"commit": COMMIT, "job": "build", "runner": "runner-01", "tree": "../up"}), 400),
        ("POST", "runners", as_json({"runner": "no name"}), 400),
        ("POST", "runners", as_json({"runner": "stranger", "url": "ftp://stranger"}), 400),
        ("POST", "runners/no%20name/leave", None, 400),
        ("POST", "runs/no%20name/failed", None, 400),
        ("POST", "status", as_json({"commit": COMMIT, "job": "build", "runner": "no name"}), 400),
        ("POST", "status", as_json({"commit": COMMIT, "job": "build", "runner": "runner-01", "state": "odd"}), 400),
        ("POST", "status", as_json({"commit": COMMIT, "job": "build", "runner": "runner-01", "state": "success"}), 409),
        ("POST", "nowhere", None, 404),
        ("GET", "status/no%20name/build", None, 400),
        ("GET", "artifacts/runner-01", None, 404),
        ("GET", f"{ARTIFACT}/no%20name.zip", None, 400),
        ("GET", f"{ARTIFACT}/missing.zip", None, 404),
        ("GET", "nowhere", None, 404),
        ("PUT", "nowhere", b"", 404),
        ("PUT", "artifacts/runner-01", b"", 404),
        ("PUT", f"{ARTIFACT}/build.zip.json", b"{}", 400),
        ("PUT", f"{ARTIFACT}/build.zip", b"not a zip", 400),
    ],
)
def test_the_coordinator_rejects_malformed_requests(
    stack: Stack, method: str, path: str, body: bytes | None, status: int
) -> None:
    assert request(stack, method, path, body) == status


def raw_put(stack: Stack, headers: str, body: bytes = b"") -> int:
    """PUT an artifact with exactly these header lines and this body (http.client adds a Content-Length itself)."""
    address = urlsplit(stack.coordinator)
    with socket.create_connection((address.hostname or "", address.port or 0), timeout=10) as connection:
        connection.sendall(f"PUT /{ARTIFACT}/build.zip HTTP/1.1\r\nHost: e2e\r\n{headers}\r\n".encode() + body)
        connection.shutdown(socket.SHUT_WR)
        return int(connection.makefile("rb").readline().split()[1])


def test_the_coordinator_wants_to_know_how_large_an_artifact_is(stack: Stack) -> None:
    assert raw_put(stack, "") == 411
    assert raw_put(stack, f"Content-Length: {2**31}\r\n") == 413  # answered before anything is sent


def test_the_coordinator_rejects_an_upload_that_ends_early(stack: Stack) -> None:
    assert raw_put(stack, "Content-Length: 1000\r\n", b"PK only part of it") == 400


LISTENER_REQUESTS = """
import json, time, urllib.error, urllib.request

def post(path, body):
    request = urllib.request.Request("http://runner-01:9000/" + path, data=body, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return [response.status, json.loads(response.read())]
    except urllib.error.HTTPError as error:
        return [error.code, json.loads(error.read())]

def offer(name, commit, tags):
    return post(f"runners/{name}/offer", json.dumps({"commit": commit, "tree_tags": tags}).encode())

for _ in range(240):  # runner-01 may still be finishing a run: it has room for one
    accepted = offer("runner-01", "c1", "docker-01")
    if accepted[1]["accepted"]:
        break
    time.sleep(0.5)
print(json.dumps({
    "not json": post("runners/runner-01/offer", b"not json"),
    "wrong path": post("elsewhere", b"{}"),
    "no such route": post("runners/runner-01/elsewhere", b"{}"),
    "unknown runner": offer("nobody", "c1", ""),
    "missing tags": offer("runner-01", "c1", "docker-02"),
    "accepted": accepted,
    "busy": offer("runner-01", "c2", "docker-01"),
    "release": post("runners/runner-01/release", json.dumps({"commit": "c1"}).encode()),
    "accepted again": offer("runner-01", "c2", "docker-01"),
    "release again": post("runners/runner-01/release", json.dumps({"commit": "c2"}).encode()),
}))
"""


def test_a_runner_answers_offers_on_its_listener(stack: Stack) -> None:
    answers = json.loads(compose("exec", "-T", "pyci", "python", "-c", LISTENER_REQUESTS))
    assert answers == {
        "not json": [400, {"error": "expected POST /runners/<name>/offer|release with JSON"}],
        "wrong path": [400, {"error": "expected POST /runners/<name>/offer|release with JSON"}],
        "no such route": [404, {"error": "no such route: POST /runners/runner-01/elsewhere"}],
        "unknown runner": [200, {"accepted": False, "reason": "unknown runner"}],
        "missing tags": [200, {"accepted": False, "reason": "missing tags"}],
        "accepted": [200, {"accepted": True}],
        "busy": [200, {"accepted": False, "reason": "busy"}],  # runner-01 has room for one run
        "release": [200, {}],
        "accepted again": [200, {"accepted": True}],
        "release again": [200, {}],
    }


def test_the_runner_image_registers_runners(stack: Stack) -> None:
    config = "/tmp/registered.toml"
    register = ["exec", "-T", "runner-01", "pyci-runner", "--config", config, "register"]
    compose(*register, "--name", "extra", "--url", "git://repo/other.git", "--tag", "a", "--tag", "b")
    compose(*register, "--name", "extra", "--url", "git://repo/other.git", "--docker-host", "tcp://engine:2375")
    written = compose("exec", "-T", "runner-01", "cat", config)
    compose("exec", "-T", "runner-01", "rm", config)
    assert written.count("[[runners]]") == 1  # registering a name again replaces the runner
    assert 'name = "extra"' in written
    assert 'docker_host = "tcp://engine:2375"' in written
