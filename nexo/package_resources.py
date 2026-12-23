from __future__ import annotations

import importlib.resources
from pathlib import Path
from typing import Final

DEFAULTS_PACKAGE: Final = "nexo.defaults"


def source_root_default_path(name: str) -> Path:
    """Return the source-tree default path used by editable installs."""
    return Path(__file__).resolve().parents[1] / name


def read_packaged_default_text(name: str) -> tuple[str, str] | None:
    """Read a packaged default file from the wheel, if it is available."""
    try:
        resource = importlib.resources.files(DEFAULTS_PACKAGE).joinpath(name)
        return resource.read_text(encoding="utf-8"), f"package:{DEFAULTS_PACKAGE}/{name}"
    except (AttributeError, FileNotFoundError, ModuleNotFoundError, OSError):
        return None
