from __future__ import annotations

import stat
from pathlib import Path

_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def is_stat_link_or_reparse_point(metadata: object) -> bool:
    """Detecta symlinks/reparse points desde metadata lstat ya leida."""

    mode = int(getattr(metadata, "st_mode", 0) or 0)
    if stat.S_ISLNK(mode):
        return True
    # ``Path.is_junction`` solo existe desde Python 3.12. Windows ya expone
    # el bit de reparse point mediante ``lstat`` en 3.10, y ese bit cubre
    # junctions, mount points y otros enlaces que no son symlinks POSIX.
    attributes = int(getattr(metadata, "st_file_attributes", 0) or 0)
    if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    return bool(getattr(metadata, "st_reparse_tag", 0))


def is_link_or_reparse_point(path: Path) -> bool:
    """Detecta symlinks/junctions tambien en Python 3.10/3.11 sobre Windows."""

    try:
        metadata = path.lstat()
    except OSError:
        return False
    return is_stat_link_or_reparse_point(metadata)
