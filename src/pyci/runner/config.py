"""Runner configuration, modeled on GitLab Runner's config.toml."""

import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pyci.constants import (
    CONFIG_DEFAULT_BRANCH,
    CONFIG_DEFAULT_BUILDS_DIR,
    CONFIG_DEFAULT_CHECK_INTERVAL,
    CONFIG_DEFAULT_CONCURRENT,
    CONFIG_DEFAULT_EXECUTOR,
    CONFIG_KEY_ADVERTISE,
    CONFIG_KEY_BRANCH,
    CONFIG_KEY_BUILDS_DIR,
    CONFIG_KEY_CHECK_INTERVAL,
    CONFIG_KEY_CONCURRENT,
    CONFIG_KEY_COORDINATOR,
    CONFIG_KEY_DOCKER_HOST,
    CONFIG_KEY_EXECUTOR,
    CONFIG_KEY_LISTEN,
    CONFIG_KEY_NAME,
    CONFIG_KEY_RUNNERS,
    CONFIG_KEY_TAGS,
    CONFIG_KEY_URL,
    CONFIG_KEY_VOLUMES,
    CONFIG_RUNNER_TABLE,
)


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    """One `[[runners]]` entry: a repository branch to watch and how to run its jobs."""

    name: str
    url: str
    branch: str = CONFIG_DEFAULT_BRANCH
    executor: str = CONFIG_DEFAULT_EXECUTOR
    tags: tuple[str, ...] = ()  # jobs run here only if all their tags are among these
    volumes: tuple[str, ...] = ()  # mounted into every job container: `/path`, `source:/path`, ...
    docker_host: str | None = None  # docker executor: DOCKER_HOST for the docker program; None keeps the environment's


@dataclass(frozen=True, slots=True)
class Config:
    concurrent: int = CONFIG_DEFAULT_CONCURRENT
    check_interval: float = CONFIG_DEFAULT_CHECK_INTERVAL
    builds_dir: Path = CONFIG_DEFAULT_BUILDS_DIR
    coordinator: str | None = None  # base URL of the fleet coordinator
    listen: str | None = None  # `host:port` on which this process answers the coordinator's offers
    advertise: str | None = None  # URL of that listener as the coordinator sees it; default `http://<listen>`
    runners: list[RunnerConfig] = field(default_factory=list)


def _load_runner(entry: dict[str, Any]) -> RunnerConfig:
    fields: dict[str, Any] = dict(entry)
    fields[CONFIG_KEY_TAGS] = tuple(fields.get(CONFIG_KEY_TAGS, ()))
    fields[CONFIG_KEY_VOLUMES] = tuple(fields.get(CONFIG_KEY_VOLUMES, ()))
    return RunnerConfig(**fields)


def load_config(path: Path) -> Config:
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text())
    return Config(
        concurrent=data.get(CONFIG_KEY_CONCURRENT, CONFIG_DEFAULT_CONCURRENT),
        check_interval=data.get(CONFIG_KEY_CHECK_INTERVAL, CONFIG_DEFAULT_CHECK_INTERVAL),
        builds_dir=Path(data.get(CONFIG_KEY_BUILDS_DIR, CONFIG_DEFAULT_BUILDS_DIR)),
        coordinator=data.get(CONFIG_KEY_COORDINATOR),
        listen=data.get(CONFIG_KEY_LISTEN),
        advertise=data.get(CONFIG_KEY_ADVERTISE),
        runners=[_load_runner(entry) for entry in data.get(CONFIG_KEY_RUNNERS, [])],
    )


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def save_config(config: Config, path: Path) -> None:
    lines = [
        f"{CONFIG_KEY_CONCURRENT} = {config.concurrent}",
        f"{CONFIG_KEY_CHECK_INTERVAL} = {config.check_interval}",
        f"{CONFIG_KEY_BUILDS_DIR} = {_quote(str(config.builds_dir))}",
    ]
    if config.coordinator is not None:
        lines.append(f"{CONFIG_KEY_COORDINATOR} = {_quote(config.coordinator)}")
    if config.listen is not None:
        lines.append(f"{CONFIG_KEY_LISTEN} = {_quote(config.listen)}")
    if config.advertise is not None:
        lines.append(f"{CONFIG_KEY_ADVERTISE} = {_quote(config.advertise)}")
    for runner in config.runners:
        lines += [
            "",
            CONFIG_RUNNER_TABLE,
            f"{CONFIG_KEY_NAME} = {_quote(runner.name)}",
            f"{CONFIG_KEY_URL} = {_quote(runner.url)}",
            f"{CONFIG_KEY_BRANCH} = {_quote(runner.branch)}",
            f"{CONFIG_KEY_EXECUTOR} = {_quote(runner.executor)}",
        ]
        if runner.volumes:
            lines.append(f"{CONFIG_KEY_VOLUMES} = [{', '.join(_quote(volume) for volume in runner.volumes)}]")
        if runner.tags:
            lines.append(f"{CONFIG_KEY_TAGS} = [{', '.join(_quote(tag) for tag in runner.tags)}]")
        if runner.docker_host is not None:
            lines.append(f"{CONFIG_KEY_DOCKER_HOST} = {_quote(runner.docker_host)}")
    path.write_text("\n".join(lines) + "\n")


def register_runner(path: Path, runner: RunnerConfig) -> Config:
    """Add a runner to the config file, replacing any runner with the same name."""
    config = load_config(path)
    runners = [r for r in config.runners if r.name != runner.name] + [runner]
    updated = replace(config, runners=runners)
    save_config(updated, path)
    return updated
