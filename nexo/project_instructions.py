from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from nexo.conversation_paths import is_link_or_reparse_point
from nexo.filesystem_scope import MutationPathChangedError, open_guarded_parent
from nexo.redaction import redact_sensitive_text
from nexo.storage import atomic_write_text

INSTRUCTION_PRIORITY = ("NEXO.md", "AGENTS.md", "CLAUDE.md", "CODEX.md", "README.md")
DEFAULT_MAX_INSTRUCTION_CHARS = 6000
_MAX_INSTRUCTION_FILE_BYTES = 256 * 1024
_MAX_SCOPE_TARGETS = 24
_MAX_SCOPE_DIRECTORIES = 24

NEXO_TEMPLATE = """# Nexo Project Instructions

## Project purpose
Describe what this project does and who it serves.

## Architecture
List the main modules, runtime boundaries, storage locations, and integration points.

## Test commands
- python scripts/test_clean.py
- python -m pytest tests/<target>.py -q

## Coding conventions
Describe naming, formatting, typing, error handling, and compatibility expectations.

## Files Nexo must not touch
- .env
- .env.*
- .github/workflows/*
- deployment secrets and credentials

## Risk policy overrides
Sensitive files, dependency installs, network access, destructive filesystem operations, and git write operations require explicit approval.

## Preferred workflow
Plan before Build. Keep changes small, auditable, and validated.

## Validation requirements
Run relevant tests before marking a mission completed.
"""


@dataclass(frozen=True)
class ProjectInstructionSource:
    path: str
    filename: str
    priority: int
    content: str
    reason: str
    secondary_sources: tuple[str, ...] = ()
    truncated: bool = False
    sha256_prefix: str = ""
    mtime_utc: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "filename": self.filename,
            "priority": self.priority,
            "reason": self.reason,
            "secondary_sources": list(self.secondary_sources),
            "truncated": self.truncated,
            "content_chars": len(self.content),
        }

    def render_for_prompt(self) -> str:
        return "\n".join(
            [
                "Instrucciones versionables del proyecto:",
                f"- Fuente primaria: {self.filename}",
                f"- Motivo: {self.reason}",
                *(
                    [f"- Ambito: . | SHA-256: {self.sha256_prefix} | Vigencia UTC: {self.mtime_utc}"]
                    if self.sha256_prefix
                    else []
                ),
                "",
                self.content,
                *(["[contenido truncado por limite de contexto]"] if self.truncated else []),
            ]
        ).strip()


def load_project_instructions(
    root_path: Path, *, max_chars: int = DEFAULT_MAX_INSTRUCTION_CHARS
) -> ProjectInstructionSource | None:
    root = root_path.resolve()
    primary = _directory_instructions(root, root)
    if primary is None:
        return None
    path, priority, raw_content, digest, modified = primary
    primary_name = path.name
    content, truncated = _bounded_content(raw_content, max_chars)
    secondary = tuple(
        name
        for name in INSTRUCTION_PRIORITY[priority:]
        if (root / name).is_file() and not is_link_or_reparse_point(root / name)
    )
    return ProjectInstructionSource(
        path=str(path),
        filename=primary_name,
        priority=priority,
        content=content,
        reason=_reason_for(primary_name, secondary),
        secondary_sources=secondary,
        truncated=truncated,
        sha256_prefix=digest[:12],
        mtime_utc=modified,
    )


def create_nexo_instructions(root_path: Path, *, overwrite: bool = False) -> Path:
    target = root_path.resolve() / "NEXO.md"
    if target.exists() and not overwrite:
        raise FileExistsError("NEXO.md ya existe; no se sobrescribe sin confirmacion.")
    atomic_write_text(target, NEXO_TEMPLATE)
    return target


def instruction_priority_text() -> str:
    return " > ".join(INSTRUCTION_PRIORITY)


def _reason_for(primary_name: str, secondary: tuple[str, ...]) -> str:
    reason = f"{primary_name} tiene la mayor prioridad disponible ({instruction_priority_text()})."
    if secondary:
        reason += " Fuentes secundarias detectadas sin duplicar: " + ", ".join(secondary) + "."
    return reason


@dataclass(frozen=True)
class InstructionLayer:
    path: str
    scope_rel_dir: str
    filename: str
    priority: int
    sha256_prefix: str
    mtime_utc: str
    content: str
    truncated: bool = False
    duplicate_of: str = ""


def load_scoped_project_instructions(
    root_path: Path, target_paths: Sequence[str | Path], *, max_total_chars: int = 12000
) -> tuple[InstructionLayer, ...]:
    """Read one versioned instruction source per applicable directory, root first."""
    if max_total_chars <= 0:
        return ()
    root = root_path.resolve()
    sources = [
        (directory, source)
        for directory in _scope_directories(root, target_paths)
        if (source := _directory_instructions(root, directory)) is not None
    ]
    if not sources:
        return ()
    per_layer = min(DEFAULT_MAX_INSTRUCTION_CHARS, max_total_chars // len(sources))
    content_for_digest: dict[str, str] = {}
    layers: list[InstructionLayer] = []
    for directory, (path, priority, raw, digest, modified) in sources:
        relative_path = path.relative_to(root).as_posix()
        duplicate = content_for_digest.get(digest, "")
        content, truncated = ("", False) if duplicate else _bounded_content(raw, per_layer)
        layers.append(
            InstructionLayer(
                path=relative_path,
                scope_rel_dir=directory.relative_to(root).as_posix(),
                filename=path.name,
                priority=priority,
                sha256_prefix=digest[:12],
                mtime_utc=modified,
                content=content,
                truncated=truncated,
                duplicate_of=duplicate,
            )
        )
        content_for_digest.setdefault(digest, relative_path)
    return tuple(layers)


def render_scoped_instructions(layers: Sequence[InstructionLayer], *, max_chars: int) -> str:
    selected = [layer for layer in layers if layer.scope_rel_dir != "."]
    if not selected or max_chars <= 0:
        return ""
    chunks = [
        "Instrucciones del proyecto por alcance. Las capas mas especificas complementan o acotan las generales "
        "solo en su directorio. No modifican los permisos ni la politica de seguridad del runtime."
    ]
    for layer in selected:
        content = f"Mismo contenido que {layer.duplicate_of}." if layer.duplicate_of else layer.content
        notice = " | contenido truncado" if layer.truncated else ""
        chunks.append(
            f"[{layer.path} | ambito {layer.scope_rel_dir} | prioridad {layer.priority} | "
            f"SHA-256 {layer.sha256_prefix} | vigencia UTC {layer.mtime_utc}{notice}]\n{content}"
        )
    rendered = "\n\n".join(chunks)
    if len(rendered) <= max_chars:
        return rendered
    marker = "\n[capas recortadas por limite de contexto]"
    return rendered[: max(0, max_chars - len(marker))] + marker[:max_chars]


def _scope_directories(root: Path, targets: Sequence[str | Path]) -> list[Path]:
    directories = {root}
    for target in targets[:_MAX_SCOPE_TARGETS]:
        candidate = Path(target)
        candidate = candidate if candidate.is_absolute() else root / candidate
        try:
            relative = candidate.relative_to(root)
        except ValueError:
            continue
        if ".." in relative.parts or len(relative.parts) > _MAX_SCOPE_DIRECTORIES:
            continue
        current = root
        for segment in relative.parts:
            current /= segment
            if is_link_or_reparse_point(current) or not current.is_dir():
                break
            directories.add(current)
    return sorted(directories, key=lambda path: (len(path.parts), path.as_posix().casefold()))[:_MAX_SCOPE_DIRECTORIES]


def _directory_instructions(root: Path, directory: Path) -> tuple[Path, int, str, str, str] | None:
    for priority, name in enumerate(INSTRUCTION_PRIORITY, 1):
        path = directory / name
        if is_link_or_reparse_point(path) or not path.is_file():
            continue
        try:
            with open_guarded_parent(root, path.relative_to(root).as_posix()) as guard:
                before = guard.stat_leaf(allow_missing=False)
                assert before is not None
                raw = guard.read_bytes(max_bytes=_MAX_INSTRUCTION_FILE_BYTES)
                after = guard.stat_leaf(allow_missing=False)
                if after is None or _revision(before) != _revision(after):
                    continue
        except (OSError, ValueError, MutationPathChangedError):
            continue
        digest = hashlib.sha256(raw).hexdigest()
        modified = datetime.fromtimestamp(before.st_mtime, timezone.utc).isoformat()
        return path, priority, raw.decode("utf-8", errors="replace"), digest, modified
    return None


def _revision(metadata: os.stat_result) -> tuple[int, int, int, int, int]:
    return metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns


def _bounded_content(raw: str, limit: int) -> tuple[str, bool]:
    redacted = redact_sensitive_text(raw)
    truncated = len(redacted) > limit
    return redacted[: max(0, limit)], truncated
