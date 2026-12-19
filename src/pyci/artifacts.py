"""Artifacts: named zip files of files from a job tree's file store, handed from one job to another.

A job declares what it publishes (`@pyci.job.artifacts({"abc.zip": ["abc.txt"]})`) and a needing job what it takes
(`@pyci.job.needs(x).artifacts({"abc.zip": ["abc.txt"]})`). The zip is not compressed (`zip -0`). Moving it between
jobs is the job of an `ArtifactTransport`, which the runner provides (a fleet coordinator); the framework only packs
and unpacks.
"""

import hashlib
import shutil
import tempfile
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pyci.constants import ARTIFACT_HASH
from pyci.files import FileStore


@dataclass(frozen=True, slots=True)
class ArtifactUpload:
    """What a job publishes: the zip `name` made of these files of its file store."""

    name: str
    files: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ArtifactDownload:
    """What a job takes: from job `job`'s zip `name`, these files, into its own file store."""

    job: str
    name: str
    files: tuple[str, ...]


class ArtifactTransport(Protocol):
    """Moves artifact zips between runners. `tree` names the producer's file store directory (`tree-<first job>`)."""

    def upload(self, job: str, tree: str, name: str, source: Path) -> None: ...

    def download(self, job: str, name: str, destination: Path) -> None: ...


def pack(store: FileStore, files: Sequence[str], destination: Path) -> None:
    """Write `files` of `store` into the uncompressed zip `destination`."""
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_STORED) as archive:
        for name in files:
            path = store.path(name)
            if not path.is_file():
                raise FileNotFoundError(f"artifact file {name!r} is not in the file store")
            archive.write(path, arcname=name)


def unpack(archive_path: Path, store: FileStore, files: Sequence[str]) -> None:
    """Extract exactly `files` from the zip into `store` (names that would leave the store are rejected)."""
    with zipfile.ZipFile(archive_path) as archive:
        members = set(archive.namelist())
        for name in files:
            if name not in members:
                raise FileNotFoundError(f"artifact has no file {name!r} (it has {sorted(members)})")
            target = store.path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, target.open("wb") as sink:
                shutil.copyfileobj(source, sink)


def describe(archive_path: Path) -> dict[str, object]:
    """The metadata kept beside a stored zip: its files with their sizes, and the zip's size and hash."""
    with zipfile.ZipFile(archive_path) as archive:
        members = [{"name": info.filename, "size": info.file_size} for info in archive.infolist()]
    return {
        "files": members,
        "size": archive_path.stat().st_size,
        ARTIFACT_HASH: hashlib.new(ARTIFACT_HASH, archive_path.read_bytes()).hexdigest(),
    }


def publish(transport: ArtifactTransport, store: FileStore, job: str, uploads: Sequence[ArtifactUpload]) -> None:
    """Pack and upload everything `job` publishes."""
    with tempfile.TemporaryDirectory() as scratch:
        for upload in uploads:
            archive = Path(scratch) / upload.name
            pack(store, upload.files, archive)
            transport.upload(job, store.root.name, upload.name, archive)


def fetch(transport: ArtifactTransport, store: FileStore, downloads: Sequence[ArtifactDownload]) -> None:
    """Download and unpack everything a job takes from the jobs it needs."""
    with tempfile.TemporaryDirectory() as scratch:
        for download in downloads:
            archive = Path(scratch) / download.name
            transport.download(download.job, download.name, archive)
            unpack(archive, store, download.files)
