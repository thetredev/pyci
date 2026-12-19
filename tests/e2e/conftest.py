"""The E2E stack: `e2e/compose.yaml` brought up once per test session.

These tests need a container engine with a Docker-compatible API (`docker compose` works with docker and, through its
socket, podman) and build the images, so the normal run deselects them (marker `e2e`, see /conftest.py):
`uv run pytest --e2e-only`.
`PYCI_E2E_KEEP=1` leaves the stack running afterwards.

When pytest measures coverage (pytest-cov), so do the containers (e2e/compose.coverage.yaml): their data is combined
with the pytest process's once the stack is down, so the report shows what the fleet ran.
"""

import os
import shutil
import tempfile
from collections.abc import Generator
from pathlib import Path

import pytest

from tests.e2e.stack import (
    COVERAGE_ENV,
    Stack,
    collect_coverage,
    compose,
    engine_socket,
    prepare_coverage,
    published_port,
    start_podman_socket,
    stop_podman_socket,
)


def coverage_data_file(config: pytest.Config) -> Path | None:
    """pytest-cov's data file, if this session measures coverage."""
    plugin = config.pluginmanager.get_plugin("_cov")
    controller = getattr(plugin, "cov_controller", None)
    if controller is None:  # --no-cov, or pytest-cov not installed
        return None
    return Path(controller.cov.config.data_file).resolve()


@pytest.fixture(scope="session")
def podman_socket() -> Generator[None]:
    """Rootless podman's API socket for the session; stopped afterwards only if this session started it."""
    started = start_podman_socket()
    yield
    if started and not os.environ.get("PYCI_E2E_KEEP"):
        stop_podman_socket()


@pytest.fixture(scope="session")
def stack(podman_socket: None, request: pytest.FixtureRequest) -> Generator[Stack]:
    if shutil.which("docker") is None:
        pytest.skip("the E2E tests need the docker command (and a running engine)")
    # Jobs with an image run on the engine of this host: the runners get its socket and a directory that exists
    # at the same path in the runners and here (the engine resolves `docker run --volume` paths on the host).
    builds = tempfile.mkdtemp(prefix="pyci-e2e-builds-")
    os.environ["PYCI_E2E_BUILDS"] = builds
    try:
        os.environ["PYCI_E2E_SOCKET"] = str(engine_socket())
    except FileNotFoundError as error:
        pytest.exit(f"E2E tests need a container engine: {error}. Start podman.socket or docker.", returncode=1)
    data_file = coverage_data_file(request.config)
    measured = Path(tempfile.mkdtemp(prefix="pyci-e2e-coverage-")) if data_file is not None else None
    if measured is not None:
        prepare_coverage(measured)
        os.environ[COVERAGE_ENV] = str(measured)
    compose("up", "--build", "--detach", "--wait")
    try:
        yield_stack = Stack(
            f"http://127.0.0.1:{published_port('pyci', 8080)}",
            f"git://127.0.0.1:{published_port('repo', 9418)}/pipeline.git",
        )
        yield_stack.wait_for_runners({"runner-01", "runner-02", "runner-03"})
        # the commit the git server starts with is run by everyone at start-up: let that settle first
        yield_stack.run_of(yield_stack.push_commit())
        yield yield_stack
    finally:
        if not os.environ.get("PYCI_E2E_KEEP"):
            compose("down", "--volumes", "--remove-orphans", check=False)
            shutil.rmtree(builds, ignore_errors=True)
        if measured is not None and data_file is not None:
            # after `down`: the runners and the coordinator write their data when they stop (SIGTERM ends them
            # cleanly). With PYCI_E2E_KEEP they still run (and keep the directory): only processes that ended are in.
            collect_coverage(measured, data_file)
            if not os.environ.get("PYCI_E2E_KEEP"):
                shutil.rmtree(measured, ignore_errors=True)
