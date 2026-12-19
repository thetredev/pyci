import shlex
import subprocess
import sys
from pathlib import Path

import pytest

import pyci
from pyci.constants import COMMAND_RUN_DIR_ENV, RUN_REPO_DIR


def test_command_joins_and_splits_arguments(tmp_path: Path) -> None:
    script = tmp_path / "write.py"
    script.write_text("import sys, pathlib; pathlib.Path('out.txt').write_text(' '.join(sys.argv[1:]))")

    pyci.command(f"{sys.executable} {script}", "a", "b", "c", cwd=tmp_path)

    assert (tmp_path / "out.txt").read_text() == "a b c"


def test_command_quotes_group_words(tmp_path: Path) -> None:
    script = tmp_path / "write.py"
    script.write_text("import sys, pathlib; pathlib.Path('out.txt').write_text('|'.join(sys.argv[1:]))")

    pyci.command(f"{sys.executable} {script} 'a b'  \"c d\" e\\ f", cwd=tmp_path)

    assert (tmp_path / "out.txt").read_text() == "a b|c d|e f"


def test_command_unbalanced_quote_raises() -> None:
    with pytest.raises(ValueError, match="quotation"):
        pyci.command("echo 'oops")


def test_command_runs_in_cwd(tmp_path: Path) -> None:
    pyci.command(sys.executable, "-c", shlex.quote("open('here','w')"), cwd=tmp_path)

    assert (tmp_path / "here").exists()


def test_command_raises_on_failure() -> None:
    with pytest.raises(subprocess.CalledProcessError):
        pyci.command(sys.executable, "-c", "raise SystemExit(3)")


def test_command_rejects_cwd_outside_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    (run_dir / RUN_REPO_DIR).mkdir(parents=True)
    monkeypatch.setenv(COMMAND_RUN_DIR_ENV, str(run_dir))

    with pytest.raises(ValueError, match="outside the run directory"):
        pyci.command(sys.executable, "-c", "0", cwd=tmp_path)
    with pytest.raises(ValueError, match="outside the run directory"):
        pyci.command(sys.executable, "-c", "0", cwd=run_dir / RUN_REPO_DIR / ".." / "..")


def test_command_rejects_symlink_out_of_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "escape").symlink_to(tmp_path)
    monkeypatch.setenv(COMMAND_RUN_DIR_ENV, str(run_dir))

    with pytest.raises(ValueError, match="outside the run directory"):
        pyci.command(sys.executable, "-c", "0", cwd=run_dir / "escape")


def test_command_allows_cwd_inside_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "repo").mkdir()
    monkeypatch.setenv(COMMAND_RUN_DIR_ENV, str(tmp_path))

    pyci.command(sys.executable, "-c", shlex.quote("open('ok','w')"), cwd=tmp_path / "repo")

    assert (tmp_path / "repo" / "ok").exists()


def test_command_checks_the_process_cwd_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setenv(COMMAND_RUN_DIR_ENV, str(run_dir))
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="outside the run directory"):
        pyci.command(sys.executable, "-c", "0")
