"""Pytest options of this repository: which tests run (`--e2e`, `--e2e-only`).

The E2E tests (`tests/e2e`) build images and need a container engine, so they are left out by default.
"""

from pathlib import Path

import pytest

E2E_DIR = Path(__file__).resolve().parent / "tests" / "e2e"

pytest_plugins = ["pytester"]


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("e2e", "PyCI end-to-end tests")
    group.addoption("--e2e", action="store_true", help="run the E2E tests in addition to the unit tests")
    group.addoption("--e2e-only", action="store_true", help="run only the E2E tests (no coverage gate)")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "e2e: tests of the Docker fleet in tests/e2e; need a container engine")
    cov = config.pluginmanager.get_plugin("_cov")
    if config.getoption("--e2e-only") and cov is not None:
        # The reports are written as usual, but the E2E tests drive containers, not the code under measurement:
        # the coverage gate does not apply. pytest-cov holds the options it read at start-up, so change those.
        cov.options.cov_fail_under = 0


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark everything under tests/e2e, then select by option; an explicit `-m` expression is left to pytest."""
    for item in items:
        if E2E_DIR in item.path.parents:
            item.add_marker(pytest.mark.e2e)
    if config.getoption("--e2e-only"):
        wanted = [item for item in items if item.get_closest_marker("e2e")]
    elif config.getoption("--e2e") or config.getoption("markexpr"):
        return
    else:
        wanted = [item for item in items if not item.get_closest_marker("e2e")]
    deselected = [item for item in items if item not in wanted]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = wanted
