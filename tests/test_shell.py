import subprocess
import sys
from pathlib import Path

import pytest

import pyci
from pyci.shell import RUN_DIR_ENV


def test_shell_joins_and_splits_arguments(tmp_path: Path) -> None:
    script = tmp_path / "write.py"
    script.write_text("import sys, pathlib; pathlib.Path('out.txt').write_text(' '.join(sys.argv[1:]))")

    pyci.shell(f"{sys.executable} {script}", "a b", "c", cwd=tmp_path)

    assert (tmp_path / "out.txt").read_text() == "a b c"


def test_shell_runs_in_cwd(tmp_path: Path) -> None:
    pyci.shell(sys.executable, "-c", "open('here','w')", cwd=tmp_path)

    assert (tmp_path / "here").exists()


def test_shell_raises_on_failure() -> None:
    with pytest.raises(subprocess.CalledProcessError):
        pyci.shell(sys.executable, "-c", "raise SystemExit(3)")


def test_shell_rejects_cwd_outside_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "repo").mkdir(parents=True)
    monkeypatch.setenv(RUN_DIR_ENV, str(run_dir))

    with pytest.raises(ValueError, match="outside the run directory"):
        pyci.shell(sys.executable, "-c", "0", cwd=tmp_path)
    with pytest.raises(ValueError, match="outside the run directory"):
        pyci.shell(sys.executable, "-c", "0", cwd=run_dir / "repo" / ".." / "..")


def test_shell_rejects_symlink_out_of_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "escape").symlink_to(tmp_path)
    monkeypatch.setenv(RUN_DIR_ENV, str(run_dir))

    with pytest.raises(ValueError, match="outside the run directory"):
        pyci.shell(sys.executable, "-c", "0", cwd=run_dir / "escape")


def test_shell_allows_cwd_inside_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "repo").mkdir()
    monkeypatch.setenv(RUN_DIR_ENV, str(tmp_path))

    pyci.shell(sys.executable, "-c", "open('ok','w')", cwd=tmp_path / "repo")

    assert (tmp_path / "repo" / "ok").exists()


def test_shell_checks_the_process_cwd_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setenv(RUN_DIR_ENV, str(run_dir))
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="outside the run directory"):
        pyci.shell(sys.executable, "-c", "0")
