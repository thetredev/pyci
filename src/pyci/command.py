"""`pyci.command`: run a command line from a job."""

import os
import shlex
import subprocess
from pathlib import Path

RUN_DIR_ENV = "PYCI_RUN_DIR"
"""Set by the runner for every process of a run: `<builds_dir>/<runner>/<commit>`, the only tree `command` runs in."""


def command(*args: str, cwd: str | os.PathLike[str] | None = None) -> None:
    """Run the command made of `args` joined by spaces; raise `CalledProcessError` if it fails.

    Every argument may itself hold several words (`command("uv run", "pytest -q")`), split like a POSIX shell does:
    quotes keep words with spaces together (`command("git commit -m 'fix it'")`), a backslash escapes.
    Output goes to the job log. The command runs in the process's working directory, the run's shared checkout,
    unless `cwd` is given (pass `ctx.repo_path` in a job that has its own git workspace).

    Under the runner the working directory, symlinks and `..` resolved, must be inside the run's directory
    (`$PYCI_RUN_DIR`), else `ValueError`. This only confines where the command starts: the command itself is not
    sandboxed and may touch any path the runner's user can.
    """
    directory = Path(cwd if cwd is not None else Path.cwd()).resolve()
    root = os.environ.get(RUN_DIR_ENV)
    if root is not None and not directory.is_relative_to(Path(root).resolve()):
        raise ValueError(f"{os.fspath(directory)!r} is outside the run directory {root!r}")
    cmd = shlex.split(" ".join(args))  # sanitize command: quotes group words, extra spaces vanish
    subprocess.run(cmd, cwd=directory, check=True)
