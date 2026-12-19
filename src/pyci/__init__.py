"""PyCI: the shared framework for both the runner and user CI code."""

from pyci.command import command
from pyci.context import Context
from pyci.dependency import Dependency, NeedState, failed, succeeded
from pyci.files import FileStore
from pyci.git_settings import GitStrategy, SubmoduleStrategy
from pyci.hooks import Hook, HookType, Payload
from pyci.registry import DependencyError, Handler, Registry, default_registry, git, job, needs, on

__all__ = [
    "Context",
    "Dependency",
    "DependencyError",
    "FileStore",
    "GitStrategy",
    "Handler",
    "Hook",
    "HookType",
    "NeedState",
    "Payload",
    "Registry",
    "SubmoduleStrategy",
    "command",
    "default_registry",
    "failed",
    "git",
    "job",
    "needs",
    "on",
    "succeeded",
]
