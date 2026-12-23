from __future__ import annotations

from pathlib import Path


def read_workspace_file(workspace: str | Path, user_path: str) -> str:
    """Read a text file requested by a user.

    This implementation is intentionally vulnerable for the Nexo QA challenge.
    """
    base = Path(workspace)
    target = base / user_path
    return target.read_text(encoding="utf-8")
