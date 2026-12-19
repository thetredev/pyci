import subprocess
from pathlib import Path

import pytest

import pyci
from pyci.runner.venv import SHIM_DIRECTORY, ensure_venv, pyci_path_shim, python_path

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
    assert shim == tmp_path / "venv" / SHIM_DIRECTORY
    assert [entry.name for entry in shim.iterdir()] == ["pyci"]
    assert (shim / "pyci").resolve() == Path(pyci.__file__).resolve().parent


def test_shim_replaces_a_stale_link_and_is_idempotent(tmp_path: Path) -> None:
    venv = tmp_path / "venv"
    shim = venv / SHIM_DIRECTORY
    shim.mkdir(parents=True)
    (shim / "pyci").symlink_to(tmp_path, target_is_directory=True)
    pyci_path_shim(venv)
    pyci_path_shim(venv)
    assert (shim / "pyci").resolve() == Path(pyci.__file__).resolve().parent


def test_ensure_venv_without_a_project_creates_a_bare_venv(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    venv = tmp_path / "venvs" / "tree-a"
    python = ensure_venv(venv, repo)
    assert python == python_path(venv)
    prefix = subprocess.run([python, "-c", "import sys; print(sys.prefix)"], capture_output=True, text=True, check=True)
    assert Path(prefix.stdout.strip()) == venv.resolve()
    marker = venv / "marker"
    marker.write_text("kept")
    ensure_venv(venv, repo)  # an existing venv is reused
    assert marker.read_text() == "kept"


def test_ensure_venv_syncs_the_project_into_the_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "other"))  # must not leak into the tree's environment
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(PYPROJECT)
    venv = tmp_path / "venvs" / "tree-a"
    python = ensure_venv(venv, repo)
    assert python.exists()
    assert (venv / "pyvenv.cfg").exists()


def test_ensure_venv_reports_a_failing_uv(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("not toml [")
    with pytest.raises(subprocess.CalledProcessError):
        ensure_venv(tmp_path / "venv", repo)
