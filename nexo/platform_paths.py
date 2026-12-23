from __future__ import annotations

import os
import sys
from pathlib import Path


def default_nexo_data_dir() -> Path:
    """Return Nexo's per-user native data directory without creating it."""

    override = os.environ.get("NEXO_DATA_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA", "").strip() or os.environ.get("APPDATA", "").strip()
        if base:
            return (Path(base) / "Nexo").resolve()
        return (Path.home() / "AppData" / "Local" / "Nexo").resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "Nexo").resolve()
    xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"
    return (base / "nexo").resolve()
