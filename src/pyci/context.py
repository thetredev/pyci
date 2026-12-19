"""Context handed to every user handler."""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class Context:
    repo_path: Path
    commit: str
    variables: dict[str, str] = field(default_factory=dict)
    data: Any = None  # free-form hand-over between jobs; whoever runs later owns changing or clearing it
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("pyci"))
