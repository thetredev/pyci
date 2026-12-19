"""Per-tree virtual environments.

A venv holds the project's dependencies (`uv sync` when the repository has a pyproject.toml) and is
used to run one job tree. PyCI itself is not installed into it: the tree process gets the runner's
own `pyci` through PYTHONPATH (a symlink in the venv directory that exposes only the `pyci` package, so the
runner's other packages cannot shadow the project's), which keeps the runner and the pipeline on one
version of the framework. PyCI has no runtime dependencies, so this works in any compatible interpreter.
"""

import os
import subprocess
import sys
from pathlib import Path

import pyci

SHIM_DIRECTORY = "pyci-path"


def python_path(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts" if os.name == "nt" else "bin") / "python"


def pyci_path_shim(venv_dir: Path) -> Path:
    """A directory containing only a link to the runner's `pyci` package, for PYTHONPATH."""
    shim = venv_dir / SHIM_DIRECTORY
    shim.mkdir(parents=True, exist_ok=True)
    link = shim / "pyci"
    package = Path(pyci.__file__).resolve().parent
    if link.is_symlink() and link.resolve() != package:
        link.unlink()
    if not link.exists():
        link.symlink_to(package, target_is_directory=True)
    return shim


def ensure_venv(venv_dir: Path, repo_path: Path) -> Path:
    """Create or update the venv for a tree and return its Python. Output goes to the process' stdout/stderr."""
    environment = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    if (repo_path / "pyproject.toml").is_file():
        environment["UV_PROJECT_ENVIRONMENT"] = str(venv_dir)
        subprocess.run(["uv", "sync", "--quiet"], cwd=repo_path, env=environment, check=True)
    elif not python_path(venv_dir).exists():
        subprocess.run(
            ["uv", "venv", "--quiet", "--python", sys.executable, str(venv_dir)], env=environment, check=True
        )
    pyci_path_shim(venv_dir)
    return python_path(venv_dir)
