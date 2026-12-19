"""Command line interface: `pyci-runner register`, `run` and `coordinator`."""

import argparse
import logging
import signal
import threading
from collections.abc import Sequence
from pathlib import Path

from pyci.constants import (
    CLI_COMMAND_COORDINATOR,
    CLI_COMMAND_REGISTER,
    CLI_COMMAND_RUN,
    CLI_LOG_FORMAT,
    CLI_PROG,
    CONFIG_DEFAULT_BRANCH,
    CONFIG_DEFAULT_EXECUTOR,
    CONFIG_DEFAULT_PATH,
    COORDINATOR_DEFAULT_DATA_DIR,
    COORDINATOR_DEFAULT_HOST,
    COORDINATOR_DEFAULT_PORT,
    LOGGER_RUNNER,
)
from pyci.runner.config import (
    Config,
    RunnerConfig,
    load_config,
    register_runner,
)
from pyci.runner.coordinator import make_server
from pyci.runner.executors import EXECUTORS
from pyci.runner.poller import Job, JobCallback, Poller
from pyci.runner.presence import Availability, Presence

logger = logging.getLogger(LOGGER_RUNNER)


def make_job_callback(config: Config) -> JobCallback:
    """Build the callback that runs a job with the executor named in its runner config."""

    def execute_job(job: Job) -> None:
        executor = EXECUTORS[job.runner.executor](config.builds_dir, config.coordinator)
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
    register.add_argument("--tag", action="append", help="a tag of this runner (repeatable)")
    register.add_argument("--volume", action="append", help="a volume mounted into every job container (repeatable)")
    register.add_argument("--docker-host", help="DOCKER_HOST for the docker program (docker executor)")

    subcommands.add_parser(CLI_COMMAND_RUN, help="Poll configured repositories and run jobs")

    coordinator = subcommands.add_parser(
        CLI_COMMAND_COORDINATOR, help="Serve the fleet coordinator: job claims and artifact storage"
    )
    coordinator.add_argument(
        "--host", default=COORDINATOR_DEFAULT_HOST, help="address to listen on (no authentication!)"
    )
    coordinator.add_argument("--port", type=int, default=COORDINATOR_DEFAULT_PORT)
    coordinator.add_argument("--data-dir", type=Path, default=COORDINATOR_DEFAULT_DATA_DIR, help="where artifacts live")
    return parser


def serve_coordinator(data_dir: Path, host: str, port: int) -> int:
    server = make_server(data_dir, host, port)
    stop = lambda *_: threading.Thread(target=server.shutdown).start()  # noqa: E731 - shutdown must not block the handler
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    address = server.server_address
    logger.info("Coordinator listening on http://%s:%s, artifacts in %s", address[0], address[1], data_dir)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format=CLI_LOG_FORMAT)
    args = build_parser().parse_args(argv)

    if args.command == CLI_COMMAND_REGISTER:
        runner = RunnerConfig(
            args.name,
            args.url,
            args.branch,
            args.executor,
            tuple(args.tag or ()),
            tuple(args.volume or ()),
            args.docker_host,
        )
        register_runner(args.config, runner)
        logger.info("Registered runner %s in %s", runner.name, args.config)
        return 0

    if args.command == CLI_COMMAND_COORDINATOR:
        return serve_coordinator(args.data_dir, args.host, args.port)

    config = load_config(args.config)
    availability = Availability(config.concurrent)
    poller = Poller(config, make_job_callback(config), availability=availability)
    presence = Presence(config, availability, poller.wake) if config.coordinator and config.listen else None
    signal.signal(signal.SIGINT, lambda *_: poller.stop())
    signal.signal(signal.SIGTERM, lambda *_: poller.stop())
    if presence is not None:
        presence.start()
    try:
        poller.run_forever()
    finally:
        if presence is not None:
            presence.stop()
    return 0
