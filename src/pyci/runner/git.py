"""Thin wrapper around the git CLI."""

import subprocess

from pyci.constants import GIT_EXECUTABLE, GIT_HEADS_REF_PREFIX


def remote_head(url: str, branch: str) -> str | None:
    """Return the commit SHA of `branch` on the remote, or None if the branch is missing."""
    result = subprocess.run(
        [GIT_EXECUTABLE, "ls-remote", url, f"{GIT_HEADS_REF_PREFIX}{branch}"],
        capture_output=True,
        text=True,
        check=True,
    )
    output = result.stdout.strip()
    return output.split()[0] if output else None
