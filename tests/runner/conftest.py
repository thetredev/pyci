import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def demo_wheel(tmp_path: Path) -> Path:
    """A minimal wheel providing the module `pyci_demo_dependency`, installable without a network."""
    directory = tmp_path / "wheels"
    directory.mkdir()
    wheel = directory / "pyci_demo_dependency-1.0-py3-none-any.whl"
    info = "pyci_demo_dependency-1.0.dist-info"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pyci_demo_dependency.py", "VALUE = 42\n")
        archive.writestr(f"{info}/METADATA", "Metadata-Version: 2.1\nName: pyci-demo-dependency\nVersion: 1.0\n")
        archive.writestr(
            f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        )
        archive.writestr(f"{info}/RECORD", "")
    return wheel
