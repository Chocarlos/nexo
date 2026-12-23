"""Auditoria local de egreso: origen del destino, vigencia y categorias sin contenido."""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from nexo.llm_providers.base import NonFallbackProviderError
from nexo.provider_egress import EgressApprovalRequired, validate_cloud_destination
from nexo.redaction import redact_sensitive_text
from nexo.storage import JsonlStore


def audit_path_for(logger: object) -> Path | None:
    value = getattr(logger, "log_file", None)
    return Path(value).parent / "provider_egress.jsonl" if isinstance(value, (str, Path)) else None


def _append(path: Path, payload: dict[str, object]) -> None:
    try:
        if path.is_symlink():
            raise ValueError("Journal no privado")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        JsonlStore(path).append({"timestamp": datetime.now(timezone.utc).isoformat(), **payload})
    except (OSError, ValueError) as exc:
        raise NonFallbackProviderError("No se pudo registrar el egreso del proveedor") from exc


@contextmanager
def audit_dispatch(
    path: Path | None,
    *,
    provider: str,
    model: str,
    cloud: bool,
    destination: str,
    grant_expires_at: float | None,
    has_messages: bool,
    has_context: bool,
    attachments: bool,
) -> Iterator[None]:
    if not cloud:
        yield
        return
    try:
        endpoint = urlsplit(validate_cloud_destination(destination))
    except ValueError:
        raise NonFallbackProviderError("Cloud egress rechazo un destination inseguro o no representable.") from None
    categories = [
        name
        for name, active in (
            ("prompt_text", has_messages),
            ("conversation_context", has_context),
            ("attachments", attachments),
        )
        if active
    ]
    payload: dict[str, object] = {
        "dispatch_id": uuid4().hex,
        "provider": redact_sensitive_text(provider, 100),
        "model": redact_sensitive_text(model, 200),
        "categories": categories,
        "destination_origin": f"{endpoint.scheme}://{endpoint.netloc}",
        "purpose": "model_completion",
    }
    if grant_expires_at is not None and math.isfinite(grant_expires_at):
        payload["grant_expires_at_epoch"] = grant_expires_at
    if path is not None:
        _append(path, {**payload, "event": "dispatch_attempt"})
    # El journal puede bloquear en E/S. Verificar vigencia despues del intento
    # durable y antes de entregar datos al adaptador, aun sin un journal.
    if grant_expires_at is not None and (not math.isfinite(grant_expires_at) or grant_expires_at <= time.time()):
        if path is not None:
            _append(path, {**payload, "event": "blocked"})
        raise NonFallbackProviderError("El permiso cloud vencio antes del despacho.")
    if path is None:
        yield
        return
    try:
        yield
    except EgressApprovalRequired:
        _append(path, {**payload, "event": "awaiting_approval"})
        raise
    except BaseException:
        _append(path, {**payload, "event": "unconfirmed"})
        raise
    else:
        _append(path, {**payload, "event": "returned"})


def read_dispatches(path: Path, *, limit: int = 50, max_bytes: int = 256 * 1024) -> list[dict[str, object]]:
    if path.is_symlink() or not path.is_file():
        return []
    with path.open("rb") as handle:
        size = path.stat().st_size
        handle.seek(max(0, size - max_bytes))
        raw = handle.read(max_bytes).decode("utf-8", errors="replace").splitlines()
    if size > max_bytes and raw:
        raw = raw[1:]
    rows = []
    for line in reversed(raw[-max(1, min(limit, 200)) :]):
        try:
            value = json.loads(line)
            if not isinstance(value, dict) or value.get("event") not in {
                "dispatch_attempt",
                "returned",
                "awaiting_approval",
                "unconfirmed",
                "blocked",
            }:
                continue
            categories = value.get("categories", [])
            detail = (
                ", ".join(x for x in categories if x in {"prompt_text", "conversation_context", "attachments"})
                if isinstance(categories, list)
                else ""
            )
            rows.append(
                {
                    "kind": "provider",
                    "at": redact_sensitive_text(str(value.get("timestamp", "")), 60),
                    "target": redact_sensitive_text(str(value.get("provider", "")), 120),
                    "event": value["event"],
                    "detail": detail or None,
                }
            )
        except (ValueError, TypeError):
            continue
    return rows
