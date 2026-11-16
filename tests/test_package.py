"""Smoke tests: the TerraMind package must import and expose a version."""

from __future__ import annotations

import re

import terramind


def test_package_imports() -> None:
    """Importing the package must not raise."""
    assert terramind is not None


def test_version_is_semver_like() -> None:
    """Version must look like MAJOR.MINOR.PATCH so tooling can parse it."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", terramind.__version__), terramind.__version__


def test_all_exports_resolve() -> None:
    """Every name advertised in __all__ must actually exist."""
    for name in terramind.__all__:
        assert hasattr(terramind, name), f"missing export: {name}"
