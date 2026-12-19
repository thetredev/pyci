"""File store: files that jobs of one tree hand to each other (`ctx.files`)."""

import os
from pathlib import Path
from typing import IO, Any

from pyci.constants import FILES_DEFAULT_ENCODING, FILES_DEFAULT_MODE


class FileStore:
    """A directory of named files, shared by the jobs of one job tree.

    Names are relative paths inside the store (subdirectories are fine); anything that would leave
    the store (absolute paths, `..`) is rejected.
    """

    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, name: str | os.PathLike[str]) -> Path:
        """The location of `name` in the store, for tools that need a path. Nothing is created."""
        target = (self.root / name).resolve()
        if not target.is_relative_to(self.root.resolve()):
            raise ValueError(f"{os.fspath(name)!r} is outside the file store")
        return target

    def open(self, name: str | os.PathLike[str], mode: str = FILES_DEFAULT_MODE, **kwargs: Any) -> IO[Any]:
        """Open a stored file like the builtin `open`, creating it (and its directories) when writing.

        The default mode `"a+"` lets the same call both write and read: it creates a missing file, writes
        always append, and reading starts at the beginning. Pass a mode for anything else, e.g. `"w"` to
        replace the content or `"rb"` for bytes. Text files default to UTF-8.
        """
        target = self.path(name)
        if mode != "r" and mode != "rb":
            target.parent.mkdir(parents=True, exist_ok=True)
        if "b" not in mode:
            kwargs.setdefault("encoding", FILES_DEFAULT_ENCODING)
        handle = open(target, mode, **kwargs)  # noqa: SIM115 - the caller owns and closes the handle
        if mode == FILES_DEFAULT_MODE:
            handle.seek(0)
        return handle
