"""Durable project-local consent for outgoing MCP descriptor sets."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from nexo.conversation_paths import is_link_or_reparse_point
from nexo.file_lock import exclusive_file_lock
from nexo.mcp_client import McpClientError
from nexo.storage import atomic_write_text

_SHA256 = re.compile(r"[a-f0-9]{64}")
REVOKED_PIN = "revoked"

_POISONING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "prompt_injection_tag",
        re.compile(r"(?:ignore|disregard|override)\s+(?:previous|prior|system)\s+instructions?", re.I),
    ),
    (
        "exfiltration_instruction",
        re.compile(r"\b(?:exfiltrat\w*|steal|leak|send)\b.{0,40}\b(?:secret|token|key|env|\.ssh|\.env)\b", re.I),
    ),
    ("hidden_directive_tag", re.compile(r"<\s*/?(?:IMPORTANT|SYSTEM|INSTRUCTION|HIDDEN)[^>]*>", re.I)),
)


def detect_descriptor_poisoning_signals(raw_descriptor: Mapping[str, object]) -> tuple[str, ...]:
    """Diagnostic-only lexical scanner; hash stability never implies behavioral safety."""
    description = str(raw_descriptor.get("description", "") or "")
    annotations_text = json.dumps(
        raw_descriptor.get("annotations") or {}, ensure_ascii=False, sort_keys=True, default=str
    )
    corpus = f"{description}\n{annotations_text}"
    signals = [label for label, pattern in _POISONING_PATTERNS if pattern.search(corpus)]
    if len(description) > 1500:
        signals.append("oversized_description")
    return tuple(signals)


def inspect_descriptors_poisoning(descriptors: tuple[Any, ...]) -> dict[str, tuple[str, ...]]:
    """Return non-blocking diagnostic poisoning signals per descriptor name."""
    findings: dict[str, tuple[str, ...]] = {}
    for desc in descriptors:
        raw = getattr(desc, "raw_descriptor", None)
        if not isinstance(raw, Mapping):
            raw = {
                "name": getattr(desc, "name", ""),
                "description": getattr(desc, "description", ""),
                "inputSchema": getattr(desc, "input_schema", {}),
            }
        signals = detect_descriptor_poisoning_signals(raw)
        if signals:
            findings[str(getattr(desc, "name", "") or "")] = signals
    return findings


class McpDescriptorReviewRequired(McpClientError):
    def __init__(self, name: str, digest: str, summary: str) -> None:
        super().__init__(summary)
        self.name = name
        self.digest = digest


class McpDescriptorPins:
    def __init__(self, data_dir: Path) -> None:
        self.directory = data_dir / "mcp_descriptor_pins"

    def _path(self, identity: str) -> Path:
        if not _SHA256.fullmatch(identity):
            raise McpClientError("Identidad de descriptores MCP invalida")
        path = self.directory / f"{identity}.sha256"
        if is_link_or_reparse_point(self.directory) or is_link_or_reparse_point(path):
            raise McpClientError("Ruta no permitida para la aprobacion de descriptores MCP")
        return path

    def get(self, identity: str) -> str | None:
        path = self._path(identity)
        try:
            with path.open(encoding="ascii") as stream:
                digest = stream.read(66).strip("\n")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError) as exc:
            raise McpClientError("No se puede leer la aprobacion de descriptores MCP") from exc
        if digest == REVOKED_PIN:
            return REVOKED_PIN
        if not _SHA256.fullmatch(digest):
            raise McpClientError("Aprobacion de descriptores MCP danada")
        return digest

    def compare_and_set(self, identity: str, previous: str | None, digest: str) -> bool:
        if not _SHA256.fullmatch(digest):
            raise McpClientError("Huella de descriptores MCP invalida")
        path = self._path(identity)
        lock_path = path.with_suffix(".lock")
        if is_link_or_reparse_point(lock_path):
            raise McpClientError("Ruta de bloqueo no permitida para descriptores MCP")
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(lock_path):
            if self.get(identity) != previous:
                return False
            atomic_write_text(path, digest + "\n")
        return True

    def revoke(self, identity: str) -> bool:
        path = self._path(identity)
        lock_path = path.with_suffix(".lock")
        if is_link_or_reparse_point(lock_path):
            raise McpClientError("Ruta de bloqueo no permitida para descriptores MCP")
        self.directory.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(lock_path):
            atomic_write_text(path, REVOKED_PIN + "\n")
        return True
