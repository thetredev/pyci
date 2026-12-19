"""Thin wrapper around the git CLI."""

import subprocess


def remote_head(url: str, branch: str) -> str | None:
    """Return the commit SHA of `branch` on the remote, or None if the branch is missing."""
    result = subprocess.run(
        ["git", "ls-remote", url, f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
        check=True,
    )
    output = result.stdout.strip()
    return output.split()[0] if output else None
