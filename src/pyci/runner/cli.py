"""Command line interface: `pyci-runner register` and `pyci-runner run`."""

import argparse
import logging
import signal
from collections.abc import Sequence
from pathlib import Path

from pyci.constants import (
    CLI_COMMAND_REGISTER,
    CLI_COMMAND_RUN,
    CLI_LOG_FORMAT,
    CLI_PROG,
    CONFIG_DEFAULT_BRANCH,
    CONFIG_DEFAULT_EXECUTOR,
    CONFIG_DEFAULT_PATH,
    LOGGER_RUNNER,
)
from pyci.runner.config import (
    Config,
    RunnerConfig,
    load_config,
    register_runner,
)
from pyci.runner.executors import EXECUTORS
from pyci.runner.poller import Job, JobCallback, Poller

logger = logging.getLogger(LOGGER_RUNNER)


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
    parser = argparse.ArgumentParser(prog=CLI_PROG)
    parser.add_argument("--config", type=Path, default=CONFIG_DEFAULT_PATH)
    subcommands = parser.add_subparsers(dest="command", required=True)

    register = subcommands.add_parser(CLI_COMMAND_REGISTER, help="Add a runner to config.toml")
    register.add_argument("--name", required=True)
    register.add_argument("--url", required=True)
    register.add_argument("--branch", default=CONFIG_DEFAULT_BRANCH)
    register.add_argument("--executor", default=CONFIG_DEFAULT_EXECUTOR)

    subcommands.add_parser(CLI_COMMAND_RUN, help="Poll configured repositories and run jobs")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format=CLI_LOG_FORMAT)
    args = build_parser().parse_args(argv)

    if args.command == CLI_COMMAND_REGISTER:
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
