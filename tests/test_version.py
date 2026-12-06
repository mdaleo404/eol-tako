from __future__ import annotations

import tomllib
from pathlib import Path

from eol_tako import __version__


def test_version_matches_pyproject() -> None:
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    with pyproject.open("rb") as handle:
        metadata = tomllib.load(handle)["project"]
    assert metadata["version"] == __version__
