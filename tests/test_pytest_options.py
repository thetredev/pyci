"""`--e2e` / `--e2e-only` (conftest.py): which tests a run selects."""

from pathlib import Path

import pytest

ROOT_CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    """A project with one unit test and one E2E test, using the repository's conftest.py."""
    pytester.makeconftest(ROOT_CONFTEST.read_text().replace("Path(__file__).resolve().parent", "Path.cwd()"))
    pytester.makepyfile(**{"tests/test_unit": "def test_unit(): ..."})
    pytester.makepyfile(**{"tests/e2e/test_stack": "def test_stack(): ..."})
    return pytester


def selected(result: pytest.RunResult) -> set[str]:
    return {line.split("::")[-1] for line in result.outlines if "::" in line and line.startswith("tests/")}


def test_default_runs_only_the_unit_tests(project: pytest.Pytester) -> None:
    result = project.runpytest_subprocess("--collect-only", "-q", "tests")
    assert selected(result) == {"test_unit"}
    assert "1/2 tests collected (1 deselected)" in result.stdout.str()


def test_e2e_adds_the_e2e_tests(project: pytest.Pytester) -> None:
    result = project.runpytest_subprocess("--collect-only", "-q", "--e2e", "tests")
    assert selected(result) == {"test_unit", "test_stack"}


def test_e2e_only_runs_only_the_e2e_tests(project: pytest.Pytester) -> None:
    result = project.runpytest_subprocess("--collect-only", "-q", "--e2e-only", "tests")
    assert selected(result) == {"test_stack"}


def test_an_explicit_marker_expression_still_selects(project: pytest.Pytester) -> None:
    result = project.runpytest_subprocess("--collect-only", "-q", "-m", "e2e", "tests")
    assert selected(result) == {"test_stack"}


def test_e2e_only_has_no_coverage_gate(project: pytest.Pytester) -> None:
    project.makepyfile(
        **{"tests/e2e/test_stack": "import other\n\n\ndef test_stack(): ..."}, other="def unused():\n    return 1\n"
    )
    args = ("--cov=other", "--cov-fail-under=100", "--cov-report=xml:coverage/cobertura.xml", "tests")
    gated = project.runpytest_subprocess("--e2e", *args)
    assert gated.ret != 0
    assert "Required test coverage" in gated.stdout.str()
    result = project.runpytest_subprocess("--e2e-only", *args)
    result.assert_outcomes(passed=1)
    assert "Required test coverage" not in result.stdout.str()
    assert (project.path / "coverage" / "cobertura.xml").exists()  # the reports are still written
