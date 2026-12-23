from __future__ import annotations

import os
import re
from pathlib import Path

from nexo.filesystem_scope import assert_lexical_chain_clean
from nexo.project_context import ProjectContextManager

INFO_PATH_RE = re.compile(r"(?:path|file|target)=([^\s]+)")
PRECEDING_PATH_RE = re.compile(r"(?:archivo|ruta|file|path|destino)\s*:\s*([^\n`]+)", re.IGNORECASE)
INLINE_PATH_RE = re.compile(
    r"^\s*(?:#|//|--|/\*)\s*(?:path|file|ruta|archivo)\s*:\s*(.+?)\s*(?:\*/)?\s*$",
    re.IGNORECASE,
)


def clean_path(raw_path: str) -> str:
    return raw_path.strip().strip("`").strip().strip('"').strip("'")


def security_clean_path(raw_path: str) -> str:
    return clean_path(raw_path).replace("\\", "/")


def _assert_lexical_not_linked_within_root(root: Path, cleaned: str) -> None:
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        cur = root
        for part in candidate.parts:
            if part in {"", "."}:
                continue
            cur = cur / part
            if os.path.lexists(cur):
                from nexo.conversation_paths import is_link_or_reparse_point

                if is_link_or_reparse_point(cur):
                    raise LinkTraversalError(f"ruta atraviesa enlace o punto de reanalisis: {cleaned}")


class LinkTraversalError(ValueError):
    """Ruta atraviesa enlace o punto de reanalisis dentro o fuera de la raiz."""


def canonical_relative_path(project_context: ProjectContextManager, raw_path: str) -> str:
    cleaned = security_clean_path(raw_path)
    if not cleaned:
        raise ValueError("ruta vacia")
    root = project_context.profile.root_path.resolve()
    _assert_lexical_not_linked_within_root(root, cleaned)
    target = project_context.resolve_path(cleaned)
    try:
        rel = target.relative_to(root).as_posix()
    except ValueError as exc:
        raise LinkTraversalError(f"ruta fuera del proyecto: {raw_path}") from exc
    assert_lexical_chain_clean(root, rel)
    return rel


def path_key(relative_path: str, *, case_sensitive_paths: bool) -> str:
    normalized = relative_path.replace("\\", "/")
    return normalized if case_sensitive_paths else normalized.casefold()


def relative_or_raw(project_context: ProjectContextManager, path: str) -> str:
    cleaned = security_clean_path(path)
    if getattr(project_context.profile, "root_path", None) is None:
        return cleaned.replace("\\", "/")
    try:
        return canonical_relative_path(project_context, cleaned)
    except (ValueError, RuntimeError):
        return ""


def path_from_block(match: re.Match[str], response_text: str, info: str, code: str) -> str:
    info_match = INFO_PATH_RE.search(info)
    if info_match:
        return clean_path(info_match.group(1))

    lines = code.splitlines()
    if lines:
        inline_match = INLINE_PATH_RE.match(lines[0])
        if inline_match:
            return clean_path(inline_match.group(1))

    prefix = response_text[max(0, match.start() - 180) : match.start()]
    prefix_matches = PRECEDING_PATH_RE.findall(prefix)
    if prefix_matches:
        return clean_path(prefix_matches[-1])
    return ""
