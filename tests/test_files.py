from pathlib import Path

import pytest

from pyci import Context, FileStore, Registry


@pytest.fixture
def store(tmp_path: Path) -> FileStore:
    return FileStore(tmp_path / "files")


def test_default_mode_writes_then_reads_the_same_call(store: FileStore) -> None:
    with store.open("abc.txt") as f:
        f.write("test")
    with store.open("abc.txt") as f:
        assert f.read() == "test"


def test_default_mode_appends_and_reads_from_the_start(store: FileStore) -> None:
    with store.open("log.txt") as f:
        f.write("one\n")
    with store.open("log.txt") as f:
        assert f.read() == "one\n"
        f.write("two\n")
    with store.open("log.txt") as f:
        assert f.read() == "one\ntwo\n"


def test_explicit_modes_behave_like_open(store: FileStore) -> None:
    with store.open("a.txt", "w") as f:
        f.write("first")
    with store.open("a.txt", "w") as f:
        f.write("second")
    with store.open("a.txt", "r") as f:
        assert f.read() == "second"
    with store.open("blob.bin", "wb") as f:
        f.write(b"\x00\x01")
    with store.open("blob.bin", "rb") as f:
        assert f.read() == b"\x00\x01"


def test_text_defaults_to_utf8_and_can_be_overridden(store: FileStore) -> None:
    with store.open("u.txt", "w") as f:
        f.write("grüße")
    assert store.path("u.txt").read_bytes() == "grüße".encode()
    with store.open("u.txt", "r", encoding="latin-1") as f:
        assert f.read() != "grüße"


def test_subdirectories_are_created_when_writing(store: FileStore) -> None:
    with store.open("reports/unit/result.txt") as f:
        f.write("ok")
    assert store.path("reports/unit/result.txt").read_text() == "ok"


def test_reading_a_missing_file_fails_without_creating_it(store: FileStore) -> None:
    with pytest.raises(FileNotFoundError):
        store.open("missing.txt", "r")
    assert not store.path("missing.txt").exists()
    assert not store.root.exists()


@pytest.mark.parametrize("name", ["../escape.txt", "/etc/passwd", "a/../../escape.txt"])
def test_names_cannot_leave_the_store(store: FileStore, name: str) -> None:
    with pytest.raises(ValueError, match="outside the file store"):
        store.open(name)
    with pytest.raises(ValueError, match="outside the file store"):
        store.path(name)


def test_context_exposes_its_store(tmp_path: Path) -> None:
    store = FileStore(tmp_path)
    context = Context(repo_path=tmp_path, commit="abc", file_store=store)
    assert context.files is store
    assert context.for_job(tmp_path / "other").files is store


def test_context_without_a_store_says_so(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no file store"):
        Context(repo_path=tmp_path, commit="abc").files  # noqa: B018


def test_files_flow_between_jobs_of_a_registry(tmp_path: Path) -> None:
    registry = Registry()
    seen: list[str] = []
    context = Context(repo_path=tmp_path, commit="abc", file_store=FileStore(tmp_path / "files"))

    @registry.job
    def x(ctx: Context) -> None:
        with ctx.files.open("abc.txt") as f:
            f.write("test")

    @registry.job.needs(x)
    def y(ctx: Context) -> None:
        with ctx.files.open("abc.txt") as f:
            seen.append(f.read())

    registry.run_jobs(context)
    assert seen == ["test"]
