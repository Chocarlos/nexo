"""Opt-in local technical diagnostics.

This module intentionally has no network client.  The exported event schema is
an allowlist of counters and bounded technical enums; prompts, file contents,
paths, repository names, secrets, tokens, patches and raw logs never enter the
record.  A future transport can consume the local JSONL export only after a
separate explicit product decision and consent flow.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from nexo.data_paths import workspace_data_dir

_FALSE_VALUES = frozenset({"", "0", "false", "no", "off", "disabled"})


def authorize_telemetry_egress(
    *,
    destination: str,
    grant: object | None,
    session_id: str | None = None,
    project_id: str | None = None,
    consume: bool = True,
) -> None:
    """Enforce I4/Q1-A egress gate before any external telemetry transmission."""
    from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict

    checked_grant = grant if isinstance(grant, EgressGrant) else None
    allowed, reason = authorize_component_egress(
        checked_grant,
        privacy_strict=is_privacy_strict(),
        category="release_metadata",
        channel="telemetry",
        destination=destination,
        session_id=session_id,
        project_id=project_id,
        consume=consume,
    )
    if not allowed:
        raise PermissionError(f"Telemetria externa bloqueada ({reason}).")


_EVENT_NAME = frozenset(
    {
        "diagnostics_built",
        "skill_catalog_read",
        "release_check",
        "extra_install",
    }
)
_ALLOWED_FIELDS = frozenset(
    {
        "available",
        "count",
        "enabled",
        "failed",
        "items",
        "lsp_available",
        "lsp_count",
        "platform",
        "status",
        "tests_available",
        "tests_failed",
        "version_major",
    }
)
_ALLOWED_STATUS = frozenset({"ok", "error", "blocked", "disabled", "available", "missing"})


def diagnostics_enabled() -> bool:
    return os.environ.get("NEXO_DIAGNOSTICS_ENABLED", "0").strip().lower() not in _FALSE_VALUES


class TechnicalTelemetry:
    """Append-only, opt-in local event writer with an intentionally tiny schema."""

    def __init__(self, workspace_path: Path) -> None:
        self.workspace = Path(workspace_path).resolve()
        self.path = workspace_data_dir(self.workspace) / "diagnostics" / "events.jsonl"

    @property
    def enabled(self) -> bool:
        return diagnostics_enabled()

    def record(self, event: str, fields: Mapping[str, object] | None = None) -> bool:
        if not self.enabled or event not in _EVENT_NAME:
            return False
        safe: dict[str, object] = {}
        for key, value in (fields or {}).items():
            if key not in _ALLOWED_FIELDS:
                continue
            if isinstance(value, bool):
                safe[key] = value
            elif isinstance(value, int) and 0 <= value <= 1_000_000_000:
                safe[key] = value
            elif key == "status" and isinstance(value, str) and value in _ALLOWED_STATUS:
                safe[key] = value
            elif key == "platform" and isinstance(value, str) and value in {"windows", "macos", "linux"}:
                safe[key] = value
        payload = {"schema": "nexo.technical_event", "version": 1, "event": event, "fields": safe}
        # Sin carpeta local escribible el evento se descarta: el diagnostico que lo registra no depende de el.
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix="telemetry-", suffix=".jsonl", dir=self.path.parent)
        except OSError:
            return False
        try:
            # Rebuild the file atomically to avoid a partial line after a crash.
            existing = self.path.read_bytes() if self.path.exists() else b""
            with os.fdopen(fd, "wb") as handle:
                handle.write(existing)
                handle.write((json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except OSError:
            return False
        finally:
            Path(temporary).unlink(missing_ok=True)
        return True
