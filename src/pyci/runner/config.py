"""Runner configuration, modeled on GitLab Runner's config.toml."""

import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("config.toml")


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    """One `[[runners]]` entry: a repository branch to watch and how to run its jobs."""

    name: str
    url: str
    branch: str = "main"
    executor: str = "local"


@dataclass(frozen=True, slots=True)
class Config:
    concurrent: int = 1
    check_interval: float = 3.0
    builds_dir: Path = Path("builds")
    runners: list[RunnerConfig] = field(default_factory=list)


def load_config(path: Path) -> Config:
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text())
    return Config(
        concurrent=data.get("concurrent", 1),
        check_interval=data.get("check_interval", 3.0),
        builds_dir=Path(data.get("builds_dir", "builds")),
        runners=[RunnerConfig(**entry) for entry in data.get("runners", [])],
    )


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def save_config(config: Config, path: Path) -> None:
    lines = [
        f"concurrent = {config.concurrent}",
        f"check_interval = {config.check_interval}",
        f"builds_dir = {_quote(str(config.builds_dir))}",
    ]
    for runner in config.runners:
        lines += [
            "",
            "[[runners]]",
            f"name = {_quote(runner.name)}",
            f"url = {_quote(runner.url)}",
            f"branch = {_quote(runner.branch)}",
            f"executor = {_quote(runner.executor)}",
        ]
    path.write_text("\n".join(lines) + "\n")


def register_runner(path: Path, runner: RunnerConfig) -> Config:
    """Add a runner to the config file, replacing any runner with the same name."""
    config = load_config(path)
    runners = [r for r in config.runners if r.name != runner.name] + [runner]
    updated = replace(config, runners=runners)
    save_config(updated, path)
    return updated
