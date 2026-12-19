"""Command line interface: `pyci-runner register` and `pyci-runner run`."""

import argparse
import logging
import signal
from collections.abc import Sequence
from pathlib import Path

from pyci.runner.config import (
    DEFAULT_CONFIG_PATH,
    Config,
    RunnerConfig,
    load_config,
    register_runner,
)
from pyci.runner.executors import EXECUTORS
from pyci.runner.poller import Job, JobCallback, Poller

logger = logging.getLogger("pyci.runner")


def make_job_callback(config: Config) -> JobCallback:
    """Build the callback that runs a job with the executor named in its runner config."""

    def execute_job(job: Job) -> None:
        executor = EXECUTORS[job.runner.executor](config.builds_dir)
        result = executor.run(job)
        if result.skipped:
            logger.warning(
                "Job %s@%s skipped: %s (log of the running job: %s)",
                job.runner.name,
                job.commit,
                result.reason,
                result.log_path,
            )
            return
        outcome = "succeeded" if result.success else "failed"
        logger.info("Job %s@%s %s (log: %s)", job.runner.name, job.commit, outcome, result.log_path)

    return execute_job


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pyci-runner")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    subcommands = parser.add_subparsers(dest="command", required=True)

    register = subcommands.add_parser("register", help="Add a runner to config.toml")
    register.add_argument("--name", required=True)
    register.add_argument("--url", required=True)
    register.add_argument("--branch", default="main")
    register.add_argument("--executor", default="local")

    subcommands.add_parser("run", help="Poll configured repositories and run jobs")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    args = build_parser().parse_args(argv)

    if args.command == "register":
        runner = RunnerConfig(args.name, args.url, args.branch, args.executor)
        register_runner(args.config, runner)
        logger.info("Registered runner %s in %s", runner.name, args.config)
        return 0

    config = load_config(args.config)
    poller = Poller(config, make_job_callback(config))
    signal.signal(signal.SIGINT, lambda *_: poller.stop())
    signal.signal(signal.SIGTERM, lambda *_: poller.stop())
    poller.run_forever()
    return 0
