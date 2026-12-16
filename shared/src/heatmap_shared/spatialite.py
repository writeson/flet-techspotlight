"""Shared SpatiaLite extension loading for SQLite connections."""

from __future__ import annotations

import glob
import sqlite3

_SPATIALITE_BREW_GLOB = "/opt/homebrew/lib/mod_spatialite*.dylib"


def spatialite_candidates() -> tuple[str, ...]:
    """Return the SpatiaLite extension module names to try, in order.

    :returns: The bare ``mod_spatialite`` name followed by any absolute
        Homebrew-installed extension binaries on this machine.
    """
    return ("mod_spatialite", *sorted(glob.glob(_SPATIALITE_BREW_GLOB)))


def load_spatialite(connection: sqlite3.Connection) -> str:
    """Load the SpatiaLite extension into a SQLite connection.

    :param connection: Open SQLite connection with extension loading enabled
        (``connection.enable_load_extension(True)`` must have been called).
    :returns: The extension module path or name that was loaded.
    :raises sqlite3.Error: When no usable SpatiaLite extension is found.
    """
    for candidate in spatialite_candidates():
        try:
            connection.load_extension(candidate)
            return candidate
        except sqlite3.Error:
            continue
    raise sqlite3.Error("no loadable SpatiaLite extension found")


def init_spatial_metadata(connection: sqlite3.Connection) -> None:
    """Initialise SpatiaLite metadata tables when they do not exist yet."""
    has_metadata = connection.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
        "AND name='geometry_columns'"
    ).fetchone()[0]
    if not has_metadata:
        connection.execute("SELECT InitSpatialMetaData(1)")
