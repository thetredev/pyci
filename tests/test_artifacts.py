import hashlib
import zipfile
from pathlib import Path

import pytest

from pyci.artifacts import ArtifactDownload, ArtifactUpload, describe, fetch, pack, publish, unpack
from pyci.files import FileStore


@pytest.fixture
def store(tmp_path: Path) -> FileStore:
    return FileStore(tmp_path / "files" / "tree-x")


def write(store: FileStore, name: str, text: str) -> None:
    with store.open(name, "w") as handle:
        handle.write(text)


def test_pack_makes_an_uncompressed_zip(store: FileStore, tmp_path: Path) -> None:
    write(store, "abc.txt", "test")
    write(store, "sub/def.txt", "more")
    archive = tmp_path / "abc.zip"
    pack(store, ["abc.txt", "sub/def.txt"], archive)
    with zipfile.ZipFile(archive) as opened:
        assert opened.namelist() == ["abc.txt", "sub/def.txt"]
        assert {info.compress_type for info in opened.infolist()} == {zipfile.ZIP_STORED}
        assert opened.read("sub/def.txt") == b"more"


def test_pack_rejects_missing_files_and_escapes(store: FileStore, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"'nope\.txt' is not in the file store"):
        pack(store, ["nope.txt"], tmp_path / "a.zip")
    with pytest.raises(ValueError, match="outside the file store"):
        pack(store, ["../x"], tmp_path / "a.zip")


def test_unpack_extracts_only_the_listed_files(store: FileStore, tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as made:
        made.writestr("abc.txt", "test")
        made.writestr("sub/def.txt", "more")
        made.writestr("skipped.txt", "no")
    unpack(archive, store, ["abc.txt", "sub/def.txt"])
    assert store.path("abc.txt").read_text() == "test"
    assert store.path("sub/def.txt").read_text() == "more"
    assert not store.path("skipped.txt").exists()


def test_unpack_rejects_missing_members_and_escapes(store: FileStore, tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as made:
        made.writestr("../evil.txt", "x")
    with pytest.raises(FileNotFoundError, match=r"has no file 'abc\.txt'"):
        unpack(archive, store, ["abc.txt"])
    with pytest.raises(ValueError, match="outside the file store"):
        unpack(archive, store, ["../evil.txt"])
    assert not (tmp_path / "files" / "evil.txt").exists()


def test_describe_lists_files_size_and_hash(store: FileStore, tmp_path: Path) -> None:
    write(store, "abc.txt", "test")
    archive = tmp_path / "abc.zip"
    pack(store, ["abc.txt"], archive)
    metadata = describe(archive)
    assert metadata["files"] == [{"name": "abc.txt", "size": 4}]
    assert metadata["size"] == archive.stat().st_size
    assert metadata["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()


class MemoryTransport:
    def __init__(self) -> None:
        self.stored: dict[tuple[str, str], bytes] = {}
        self.trees: list[str] = []

    def upload(self, job: str, tree: str, name: str, source: Path) -> None:
        self.stored[(job, name)] = source.read_bytes()
        self.trees.append(tree)

    def download(self, job: str, name: str, destination: Path) -> None:
        destination.write_bytes(self.stored[(job, name)])


def test_publish_then_fetch_moves_files_between_stores(store: FileStore, tmp_path: Path) -> None:
    write(store, "abc.txt", "test")
    transport = MemoryTransport()
    publish(transport, store, "x", [ArtifactUpload("abc.zip", ("abc.txt",))])
    assert transport.trees == ["tree-x"]
    other = FileStore(tmp_path / "files" / "tree-y")
    fetch(transport, other, [ArtifactDownload("x", "abc.zip", ("abc.txt",))])
    assert other.path("abc.txt").read_text() == "test"
