"""A coordinator on a free local port, for the tests that need one (the fleet, the worker's announcements)."""

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

from pyci.runner.coordination import CoordinatorClient
from pyci.runner.coordinator import CoordinatorState, make_server
from pyci.runner.members import Members

COMMIT = "abc123"


class Coordinator:
    def __init__(
        self, url: str, data_dir: Path, state: CoordinatorState, host: str, port: int, members: Members
    ) -> None:
        self.url, self.data_dir, self.state, self.host, self.port = url, data_dir, state, host, port
        self.members = members

    def client(
        self,
        runner: str,
        tags: tuple[str, ...] = (),
        poll_interval: float = 0.01,
        wait_timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> CoordinatorClient:
        return CoordinatorClient(
            self.url,
            runner,
            COMMIT,
            tags,
            poll_interval=poll_interval,
            wait_timeout=wait_timeout,
            sleep=sleep,
            clock=clock,
        )


@contextmanager
def serve(data_dir: Path) -> Generator[Coordinator]:
    members = Members()
    state = CoordinatorState(members)
    server = make_server(data_dir, "127.0.0.1", 0, state, members)
    host, port = str(server.server_address[0]), int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield Coordinator(f"http://{host}:{port}", data_dir, state, host, port, members)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
