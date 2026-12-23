from __future__ import annotations

import stat
from dataclasses import dataclass
from pathlib import Path

from nexo.conversation_paths import is_link_or_reparse_point


@dataclass(frozen=True)
class _FakeStat:
    st_mode: int = stat.S_IFDIR
    st_file_attributes: int = 0
    st_reparse_tag: int = 0


class _FakePath:
    def __init__(self, metadata: _FakeStat) -> None:
        self._metadata = metadata

    def lstat(self) -> _FakeStat:
        return self._metadata


def test_windows_reparse_attribute_detects_junction_without_path_is_junction() -> None:
    metadata = _FakeStat(st_file_attributes=getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400))

    assert is_link_or_reparse_point(_FakePath(metadata)) is True  # type: ignore[arg-type]


def test_reparse_tag_is_a_fail_safe_fallback_for_older_python(tmp_path: Path) -> None:
    assert is_link_or_reparse_point(_FakePath(_FakeStat(st_reparse_tag=0xA0000003))) is True  # type: ignore[arg-type]
    assert is_link_or_reparse_point(tmp_path) is False
