"""Writes the runner's `config.toml` from environment variables; the entrypoint of the runner image runs it.

Nothing about the repository, the fleet or the runner is baked into the image: an env file configures it (see
`runner.env`). Run as `python render_config.py <path of the config.toml>`.

    PYCI_REPO_URL          the git repository to watch (required)
    PYCI_REPO_BRANCH       its branch                                       (default: main)
    PYCI_COORDINATOR_URL   the fleet coordinator, e.g. http://pyci:8080     (default: none: a lone runner)
    PYCI_CHECK_INTERVAL    seconds between polls                            (default: 3)
    PYCI_CONCURRENT        runs at the same time                            (default: 1)
    PYCI_BUILDS_DIR        where runs live                                  (default: /var/lib/pyci/builds)
    PYCI_LISTEN            host:port to answer the coordinator on           (default: 0.0.0.0:9000 with a coordinator)
    RUNNER_NAME            the runner's name                                (default: the host name)
    RUNNER_TAGS            comma separated tags                             (default: none)
    RUNNER_EXECUTOR        local, docker or podman                          (default: local)
    RUNNER_VOLUMES         comma or newline separated volume specs          (default: none)
    RUNNER_DOCKER_HOST     DOCKER_HOST for the docker program               (default: unset)
    RUNNER_ADVERTISE       how the coordinator reaches this runner          (default: http://<RUNNER_NAME>:<port>)
"""

import os
import re
import socket
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from pyci.runner.config import Config, RunnerConfig, save_config

DEFAULT_BUILDS_DIR = "/var/lib/pyci/builds"
DEFAULT_LISTEN = "0.0.0.0:9000"


def _list(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in re.split(r"[,\n]", value) if item.strip())


def build_config(environ: Mapping[str, str]) -> Config:
    """The `Config` the environment describes; raises `ValueError` if the repository is missing."""
    url = environ.get("PYCI_REPO_URL", "").strip()
    if not url:
        raise ValueError("PYCI_REPO_URL is not set: say which git repository this runner watches")
    name = environ.get("RUNNER_NAME", "").strip() or socket.gethostname()
    runner = RunnerConfig(
        name,
        url,
        environ.get("PYCI_REPO_BRANCH", "").strip() or "main",
        environ.get("RUNNER_EXECUTOR", "").strip() or "local",
        _list(environ.get("RUNNER_TAGS", "")),
        _list(environ.get("RUNNER_VOLUMES", "")),
        environ.get("RUNNER_DOCKER_HOST", "").strip() or None,
    )
    coordinator = environ.get("PYCI_COORDINATOR_URL", "").strip() or None
    listen = (environ.get("PYCI_LISTEN", "").strip() or DEFAULT_LISTEN) if coordinator else None
    advertise = None
    if listen is not None:
        port = listen.rpartition(":")[2]
        advertise = environ.get("RUNNER_ADVERTISE", "").strip() or f"http://{name}:{port}"
    return Config(
        concurrent=int(environ.get("PYCI_CONCURRENT", "") or 1),
        check_interval=float(environ.get("PYCI_CHECK_INTERVAL", "") or 3.0),
        builds_dir=Path(environ.get("PYCI_BUILDS_DIR", "").strip() or DEFAULT_BUILDS_DIR),
        runners=[runner],
        coordinator=coordinator,
        listen=listen,
        advertise=advertise,
    )


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: render_config.py <config.toml>", file=sys.stderr)
        return 2
    try:
        config = build_config(os.environ if environ is None else environ)
    except ValueError as error:
        print(f"render_config: {error}", file=sys.stderr)
        return 2
    path = Path(args[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    save_config(config, path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
