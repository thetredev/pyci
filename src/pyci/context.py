"""Context handed to every user handler and job."""

import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class SharedState:
    """State shared by every job's Context of one run (see `Context.data`)."""

    data: Any = None


@dataclass(slots=True)
class Context:
    repo_path: Path
    commit: str
    variables: dict[str, str] = field(default_factory=dict)
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("pyci"))
    shared: SharedState = field(default_factory=SharedState, repr=False)

    @property
    def data(self) -> Any:
        """Free-form hand-over between jobs; whoever runs later owns changing or clearing it."""
        return self.shared.data

    @data.setter
    def data(self, value: Any) -> None:
        self.shared.data = value

    def for_job(self, repo_path: Path) -> Context:
        """A Context for one job working in `repo_path`; `data`, `variables` and `logger` stay shared."""
        return replace(self, repo_path=repo_path)
