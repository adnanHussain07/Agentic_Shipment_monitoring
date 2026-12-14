"""Locate repo files without depending on the current working directory."""

from functools import lru_cache
from pathlib import Path


@lru_cache
def repo_root() -> Path:
    """Walk up from this file so scripts, tests and the app all agree on the root."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "fixtures" / "shipments.json").is_file():
            return parent
    raise FileNotFoundError("repo root not found: no parent folder has fixtures/shipments.json")


def fixtures_dir() -> Path:
    return repo_root() / "fixtures"
