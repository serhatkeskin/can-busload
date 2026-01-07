from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from busload.dbc import Network, load_dbc

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
BUILD = Path(os.environ.get("BUSLOAD_BUILD", ROOT / "build"))


@pytest.fixture(scope="session")
def powertrain() -> Network:
    return load_dbc(EXAMPLES / "powertrain.dbc")


@pytest.fixture(scope="session")
def adas() -> Network:
    return load_dbc(EXAMPLES / "adas_fd.dbc")


def binary(name: str) -> Path:
    """A binary from the CMake build; skipped when missing unless BUSLOAD_REQUIRE_NATIVE=1."""
    path = BUILD / name
    if path.exists():
        return path
    found = shutil.which(name)
    if found:
        return Path(found)
    if os.environ.get("BUSLOAD_REQUIRE_NATIVE") == "1":
        pytest.fail(f"{name} not built in {BUILD}")
    pytest.skip(f"{name} not built (cmake -S cpp -B build && cmake --build build)")
