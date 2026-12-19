"""Context handed to every user handler."""

import logging
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class Context:
    repo_path: Path
    commit: str
    variables: dict[str, str] = field(default_factory=dict)
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("pyci"))
