"""Foto del workspace antes y despues de un turno (``nexo exec`` y evaluaciones).

Mide lo que cambio de verdad en disco, venga de donde venga: ``write_file``,
``apply_file_diff``, un patch o un comando. No depende del ``RepoPatcher``: las ediciones
del bucle de tools no dejan registro de parche, asi que su diff no existiria por esa via.

La foto es barata y acotada: recorre el arbol sin entrar en ``DEFAULT_IGNORED_DIRS`` ni en
enlaces, guarda ``(tamano, mtime)`` de cada archivo y el texto solo de los pequenos
(``MAX_TEXT_BYTES``) hasta un presupuesto total (``MAX_STORED_BYTES``). Un archivo grande o
binario que cambia aparece como cambiado, sin diff.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from nexo.patch_hunks import DIFF_CHAR_LIMIT, render_unified
from nexo.project_context import DEFAULT_IGNORED_DIRS

MAX_FILES = 20_000
MAX_TEXT_BYTES = 200_000
MAX_STORED_BYTES = 64 * 1024 * 1024
MAX_REPORTED_PATHS = 100
_BINARY_SNIFF_BYTES = 8192


@dataclass(frozen=True)
class _Entry:
    size: int
    mtime_ns: int
    text: str | None  # None: archivo grande, binario o fuera de presupuesto


@dataclass(frozen=True)
class WorkspaceChange:
    path: str
    kind: str  # added | modified | deleted
    diff: str  # vacio si no hay texto comparable


@dataclass(frozen=True)
class WorkspaceDiff:
    changes: tuple[WorkspaceChange, ...] = ()
    scan_truncated: bool = False
    diff_truncated: bool = False
    text: str = ""
    paths: tuple[str, ...] = field(default=())


class WorkspaceSnapshot:
    def __init__(self, root: Path, entries: dict[str, _Entry], truncated: bool) -> None:
        self.root = root
        self.entries = entries
        self.truncated = truncated

    @classmethod
    def take(
        cls, root: Path, ignored_dirs: set[str] | frozenset[str] = frozenset(DEFAULT_IGNORED_DIRS)
    ) -> WorkspaceSnapshot:
        base = Path(root)
        entries: dict[str, _Entry] = {}
        stored = 0
        truncated = False
        for current, directories, files in os.walk(base, followlinks=False):
            directories[:] = sorted(
                name for name in directories if name not in ignored_dirs and not (Path(current) / name).is_symlink()
            )
            for name in sorted(files):
                if len(entries) >= MAX_FILES:
                    truncated = True
                    break
                path = Path(current) / name
                try:
                    if path.is_symlink():
                        continue
                    stat = path.stat()
                except OSError:
                    continue
                text: str | None = None
                if stat.st_size <= MAX_TEXT_BYTES and stored + stat.st_size <= MAX_STORED_BYTES:
                    text = _read_text(path)
                    stored += stat.st_size if text is not None else 0
                relative = path.relative_to(base).as_posix()
                entries[relative] = _Entry(size=stat.st_size, mtime_ns=stat.st_mtime_ns, text=text)
            if truncated:
                break
        return cls(base, entries, truncated)

    def diff_to(self, later: WorkspaceSnapshot) -> WorkspaceDiff:
        changes: list[WorkspaceChange] = []
        for path in sorted(set(self.entries) | set(later.entries)):
            before, after = self.entries.get(path), later.entries.get(path)
            if before is None and after is not None:
                changes.append(WorkspaceChange(path, "added", _render(path, None, after)))
            elif after is None and before is not None:
                changes.append(WorkspaceChange(path, "deleted", _render(path, before, None)))
            elif before is not None and after is not None and _changed(before, after):
                changes.append(WorkspaceChange(path, "modified", _render(path, before, after)))
        sections: list[str] = []
        used = 0
        diff_truncated = False
        for change in changes:
            if not change.diff:
                continue
            if used + len(change.diff) > DIFF_CHAR_LIMIT:
                diff_truncated = True
                break
            sections.append(change.diff)
            used += len(change.diff) + 1
        return WorkspaceDiff(
            changes=tuple(changes),
            scan_truncated=self.truncated or later.truncated,
            diff_truncated=diff_truncated,
            text="\n".join(sections),
            paths=tuple(change.path for change in changes[:MAX_REPORTED_PATHS]),
        )


def _read_text(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:_BINARY_SNIFF_BYTES]:
        return None
    return raw.decode("utf-8", errors="replace")


def _changed(before: _Entry, after: _Entry) -> bool:
    if before.text is not None and after.text is not None:
        return before.text != after.text  # un mtime nuevo con el mismo contenido no es un cambio
    return before.size != after.size or before.mtime_ns != after.mtime_ns


def _render(path: str, before: _Entry | None, after: _Entry | None) -> str:
    old = before.text if before is not None else ""
    new = after.text if after is not None else ""
    if (before is not None and before.text is None) or (after is not None and after.text is None):
        return ""  # binario o grande: cambio sin diff
    lines = render_unified(
        old or "",
        new or "",
        fromfile="/dev/null" if before is None else f"a/{path}",
        tofile="/dev/null" if after is None else f"b/{path}",
    )
    return "\n".join(lines)
