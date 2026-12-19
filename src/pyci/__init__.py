"""PyCI: the shared framework for both the runner and user CI code."""

from pyci.context import Context
from pyci.events import Event, EventType
from pyci.files import FileStore
from pyci.git_settings import GitStrategy, SubmoduleStrategy
from pyci.registry import DependencyError, Handler, Registry, default_registry, git, job, needs, on

__all__ = [
    "Context",
    "DependencyError",
    "Event",
    "EventType",
    "FileStore",
    "GitStrategy",
    "Handler",
    "Registry",
    "SubmoduleStrategy",
    "default_registry",
    "git",
    "job",
    "needs",
    "on",
]
