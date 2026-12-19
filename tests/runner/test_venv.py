import logging
import subprocess
from pathlib import Path

import pytest

import pyci
from pyci.constants import (
    ENV_VIRTUAL_ENV,
    LOGGER_FRAMEWORK,
    RUN_TREE_PREFIX,
    RUN_VENVS_DIR,
    UV_EXECUTABLE,
    VENV_PROJECT_FILE,
    VENV_REQUIREMENTS_FILE,
    VENV_SHIM_DIRECTORY,
    VENV_SHIM_LINK,
)
from pyci.runner.venv import ensure_venv, pyci_path_shim, python_path

PYPROJECT = """
[project]
name = "sample"
version = "0"
requires-python = ">=3.10"
dependencies = []

[tool.uv]
package = false
"""


def test_shim_exposes_only_the_runners_pyci(tmp_path: Path) -> None:
    shim = pyci_path_shim(tmp_path / "venv")
    assert shim == tmp_path / "venv" / VENV_SHIM_DIRECTORY
    assert [entry.name for entry in shim.iterdir()] == [VENV_SHIM_LINK]
    assert (shim / VENV_SHIM_LINK).resolve() == Path(pyci.__file__).resolve().parent


def test_shim_replaces_a_stale_link_and_is_idempotent(tmp_path: Path) -> None:
    venv = tmp_path / "venv"
    shim = venv / VENV_SHIM_DIRECTORY
    shim.mkdir(parents=True)
    (shim / VENV_SHIM_LINK).symlink_to(tmp_path, target_is_directory=True)
    pyci_path_shim(venv)
    pyci_path_shim(venv)
    assert (shim / VENV_SHIM_LINK).resolve() == Path(pyci.__file__).resolve().parent


def test_ensure_venv_without_a_project_creates_a_bare_venv(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    venv = tmp_path / RUN_VENVS_DIR / f"{RUN_TREE_PREFIX}a"
    python = ensure_venv(venv, repo)
    assert python == python_path(venv)
    prefix = subprocess.run([python, "-c", "import sys; print(sys.prefix)"], capture_output=True, text=True, check=True)
    assert Path(prefix.stdout.strip()) == venv.resolve()
    marker = venv / "marker"
    marker.write_text("kept")
    ensure_venv(venv, repo)  # an existing venv is reused
    assert marker.read_text() == "kept"


def test_ensure_venv_syncs_the_project_into_the_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VIRTUAL_ENV, str(tmp_path / "other"))  # must not leak into the tree's environment
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / VENV_PROJECT_FILE).write_text(PYPROJECT)
    venv = tmp_path / RUN_VENVS_DIR / f"{RUN_TREE_PREFIX}a"
    python = ensure_venv(venv, repo)
    assert python.exists()
    assert (venv / "pyvenv.cfg").exists()


def test_ensure_venv_reports_a_failing_uv(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / VENV_PROJECT_FILE).write_text("not toml [")
    with pytest.raises(subprocess.CalledProcessError):
        ensure_venv(tmp_path / "venv", repo)


def test_ensure_venv_installs_requirements_txt(tmp_path: Path, demo_wheel: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / VENV_REQUIREMENTS_FILE).write_text(f"{demo_wheel}\n")
    python = ensure_venv(tmp_path / RUN_VENVS_DIR / f"{RUN_TREE_PREFIX}a", repo)
    result = subprocess.run(
        [python, "-c", "import pyci_demo_dependency; print(pyci_demo_dependency.VALUE)"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "42"


def test_ensure_venv_installs_requirements_txt_on_top_of_the_project(tmp_path: Path, demo_wheel: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / VENV_PROJECT_FILE).write_text(PYPROJECT)
    (repo / VENV_REQUIREMENTS_FILE).write_text(f"{demo_wheel}\n")
    python = ensure_venv(tmp_path / RUN_VENVS_DIR / f"{RUN_TREE_PREFIX}a", repo)
    subprocess.run([python, "-c", "import pyci_demo_dependency"], check=True)


def test_ensure_venv_reports_a_failing_requirements_install(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / VENV_REQUIREMENTS_FILE).write_text("/nonexistent/pkg-1.0-py3-none-any.whl\n")
    with pytest.raises(subprocess.CalledProcessError):
        ensure_venv(tmp_path / "venv", repo)


def test_ensure_venv_without_requirements_txt_does_not_run_pip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    commands: list[list[str]] = []
    real_run = subprocess.run

    def recording_run(command: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        return real_run(command, *args, **kwargs)  # ty: ignore[no-matching-overload]

    monkeypatch.setattr(subprocess, "run", recording_run)
    ensure_venv(tmp_path / "venv", repo)
    assert all(command[:3] != [UV_EXECUTABLE, "pip", "install"] for command in commands)


def test_ensure_venv_logs_each_preparation_step(
    tmp_path: Path, demo_wheel: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / VENV_REQUIREMENTS_FILE).write_text(f"{demo_wheel}\n")
    venv = tmp_path / "venv"
    with caplog.at_level(logging.INFO, logger=LOGGER_FRAMEWORK):
        ensure_venv(venv, repo)
        ensure_venv(venv, repo)
    messages = [record.getMessage() for record in caplog.records]
    assert any("creating (uv venv)" in message for message in messages)
    assert any("reusing the existing venv" in message for message in messages)
    assert sum("installing packages from requirements.txt" in message for message in messages) == 2
    assert sum(message.endswith("ready") for message in messages) == 2


def test_ensure_venv_logs_the_project_sync(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / VENV_PROJECT_FILE).write_text(PYPROJECT)
    with caplog.at_level(logging.INFO, logger=LOGGER_FRAMEWORK):
        ensure_venv(tmp_path / "venv", repo)
    assert any("uv sync" in record.getMessage() for record in caplog.records)
