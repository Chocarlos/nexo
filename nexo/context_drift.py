from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path

from nexo.project_context import ProjectContextManager


class ContextDriftDetector:
    def __init__(self, project_context: ProjectContextManager) -> None:
        self.project_context = project_context
        self._hashes: dict[str, str] = {}

    def register(self, paths: Iterable[str]) -> None:
        for raw_path in paths:
            normalized = self._normalize(raw_path)
            digest = self._hash_file(normalized)
            if digest is None:
                continue
            self._hashes[normalized] = digest

    def check_drift(self) -> tuple[str, ...]:
        stale: list[str] = []
        for path, previous_digest in list(self._hashes.items()):
            current_digest = self._hash_file(path)
            if current_digest != previous_digest:
                stale.append(path)
        return tuple(stale)

    def get_drifted_paths(self) -> tuple[str, ...]:
        return self.check_drift()

    def invalidate(self, paths: Iterable[str] | None = None) -> tuple[str, ...]:
        if paths is None:
            stale = tuple(self._hashes)
            self._hashes.clear()
            return stale

        invalidated: list[str] = []
        for raw_path in paths:
            normalized = self._normalize(raw_path)
            if normalized in self._hashes:
                invalidated.append(normalized)
                del self._hashes[normalized]
        return tuple(dict.fromkeys(invalidated))

    def _hash_file(self, raw_path: str) -> str | None:
        try:
            target = self.project_context.resolve_path(raw_path)
        except ValueError:
            return None
        if not target.is_file():
            return None
        digest = hashlib.md5()
        with target.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _normalize(self, raw_path: str | Path) -> str:
        try:
            candidate = self.project_context.resolve_path(str(raw_path))
            return candidate.relative_to(self.project_context.profile.root_path).as_posix()
        except (OSError, ValueError):
            return str(raw_path).replace("\\", "/").strip()
