"""Sanitizacion de payloads de aprobacion/egress del bridge.

Funciones puras extraidas de ``nexo/bridge/session.py`` (Ola 0 del programa
T-INTEGRACION-ARNES) para respetar su techo de LOC: validan y redactan los
payloads que cruzan el bridge hacia Desktop antes de emitirse. ``session.py``
re-exporta los nombres que tests y runtime_approvals consumen via
``nexo.bridge.session``; el resto son internos de este modulo.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

import nexo.bridge.protocol as protocol
from nexo.bridge.tool_approval import approval_risk_payload
from nexo.patcher import PendingPatch
from nexo.redaction import redact_sensitive_text


def _detect_pending_approval(engine: Any, *, job_id: str = "") -> dict[str, Any] | None:
    """Detecta una aprobacion pendiente tras un turno (espeja _matches_strict_confirmation).

    Devuelve kwargs para ``events.approval`` o None. El payload puede incluir
    ``diff``/``files`` revisables para Desktop, pero todo texto derivado del
    patch/action debe pasar por redaccion antes de cruzar el bridge. Los campos
    de control de aprobacion siguen el contrato de ``nexo/commands/shared.py``.
    """

    if job_id:
        return _detect_runtime_pending_approval(engine, job_id=job_id)
    for attr, kind in (("pending_patch", "patch"), ("pending_action", "action")):
        pending = getattr(engine, attr, None)
        if pending is None:
            continue
        return _approval_payload_from_pending(pending, kind, engine=engine)

    plan = getattr(engine, "pending_plan", None)
    if plan is not None:
        return _approval_payload_from_pending(plan, "plan", engine=engine)
    return _detect_runtime_pending_approval(engine)


def _approval_payload_from_pending(
    pending: Any,
    kind: str,
    *,
    engine: Any,
    job_id: str = "",
    artifacts: dict[str, Any] | None = None,
    affected_paths: Iterable[Any] = (),
    summary_fallback: str = "",
) -> dict[str, Any]:
    policy = _field_str(pending, "confirmation_policy")
    strict = policy == "confirm_strict"
    token = _field_str(pending, "confirmation_token") if strict else ""
    files, diff = _review_payload(pending, engine=engine, artifacts=artifacts or {}, affected_paths=affected_paths)
    payload: dict[str, Any] = {
        "kind": kind,
        "confirm_strict": strict,
        "confirmation_token": token,
        "summary": redact_sensitive_text(_pending_summary(pending, kind, fallback=summary_fallback)),
    }
    payload.update(approval_risk_payload(pending, engine))
    if job_id:
        payload["job_id"] = job_id
    if files:
        payload["files"] = files
    if diff:
        payload["diff"] = diff
    return payload


def _detect_runtime_pending_approval(engine: Any, *, job_id: str = "") -> dict[str, Any] | None:
    runtime = getattr(engine, "agent_runtime", None)
    if runtime is None:
        return None
    try:
        pending_jobs = list(runtime.pending_approvals())
    except Exception:  # noqa: BLE001 - los approvals de runtime no deben tumbar un turno bridge
        return None
    active_id = str(getattr(runtime, "active_job_id", "") or "")
    if active_id:
        pending_jobs.sort(key=lambda job: 0 if str(getattr(job, "job_id", "") or "") == active_id else 1)
    for job in pending_jobs:
        if job.status in {"completed", "failed", "cancelled"} or (job_id and job.job_id != job_id):
            continue
        payload = _approval_payload_from_job(job, engine=engine)
        if payload is not None:
            return payload
    return None


def _approval_payload_from_job(job: Any, *, engine: Any) -> dict[str, Any] | None:
    artifacts = _dict_payload(getattr(job, "artifacts", None))
    job_id = str(getattr(job, "job_id", "") or "").strip()
    affected_paths = tuple(getattr(job, "affected_paths", ()) or ())
    pending_patch = _dict_payload(getattr(job, "pending_patch", None))
    if pending_patch:
        return _approval_payload_from_pending(
            pending_patch,
            "patch",
            engine=engine,
            job_id=job_id,
            artifacts=artifacts,
            affected_paths=affected_paths,
            summary_fallback=str(getattr(job, "objective", "") or ""),
        )
    for artifact_key, kind in (
        ("cloud_fallback_approval", "cloud_fallback"),
        ("provider_egress_approval", "provider_egress"),
    ):
        approval = _dict_payload(artifacts.get(artifact_key))
        if approval:
            return _approval_payload_from_egress(
                approval,
                kind=kind,
                job_id=job_id,
                conversation_id=str(getattr(getattr(engine, "conversation_scope", None), "conversation_id", "") or ""),
                summary_fallback=str(getattr(job, "objective", "") or ""),
            )
    pending_action = _dict_payload(artifacts.get("pending_action"))
    if pending_action:
        return _approval_payload_from_pending(
            pending_action,
            "action",
            engine=engine,
            job_id=job_id,
            artifacts=artifacts,
            affected_paths=affected_paths,
            summary_fallback=str(getattr(job, "objective", "") or ""),
        )
    plan = _dict_payload(getattr(job, "plan", None))
    if plan:
        return _approval_payload_from_pending(
            plan,
            "plan",
            engine=engine,
            job_id=job_id,
            artifacts=artifacts,
            affected_paths=affected_paths,
            summary_fallback=str(getattr(job, "objective", "") or ""),
        )
    if bool(getattr(job, "requires_approval", False)):
        return _approval_payload_from_pending(
            artifacts,
            "action",
            engine=engine,
            job_id=job_id,
            artifacts=artifacts,
            affected_paths=affected_paths,
            summary_fallback=str(getattr(job, "objective", "") or "Accion pendiente de aprobacion."),
        )
    return None


def _approval_payload_from_egress(
    approval: dict[str, Any],
    *,
    kind: str,
    job_id: str,
    conversation_id: str,
    summary_fallback: str,
) -> dict[str, Any] | None:
    if not job_id or kind not in {"cloud_fallback", "provider_egress"}:
        return None
    policy = str(approval.get("confirmation_policy", "confirm") or "confirm")
    if policy not in {"confirm", "confirm_strict"}:
        raise ValueError("Egress confirmation_policy invalido")
    strict = policy == "confirm_strict"
    confirmation_token = _safe_egress_text(approval.get("confirmation_token"), max_chars=200) if strict else ""
    if strict and not confirmation_token:
        raise ValueError("Egress strict sin confirmation_token seguro")
    parent_conversation_id = protocol.validate_conversation_id(conversation_id)
    artifact_conversation_id = protocol.validate_conversation_id(approval.get("conversation_id"))
    if artifact_conversation_id != parent_conversation_id:
        raise ValueError("Egress pertenece a otra conversacion")
    payload: dict[str, Any] = {
        "kind": kind,
        "confirm_strict": strict,
        "confirmation_token": confirmation_token,
        # El objective del job puede contener rutas o secretos. El consentimiento
        # se basa solo en el manifiesto allowlisted de abajo.
        "summary": "Transferencia a proveedor pendiente de aprobacion.",
        "job_id": job_id,
        "egress": _safe_egress_preview(approval, kind=kind),
    }
    return payload


def _safe_egress_preview(
    approval: dict[str, Any],
    *,
    kind: str = "provider_egress",
) -> dict[str, Any]:
    if kind == "cloud_fallback":
        if "attachments" not in approval or "manifests" in approval:
            raise ValueError("Cloud fallback requiere solo attachments")
        collection = "attachments"
        minimum_items = 0
    elif kind == "provider_egress":
        if "manifests" not in approval or "attachments" in approval:
            raise ValueError("Provider egress requiere solo manifests")
        collection = "manifests"
        minimum_items = 1
    else:
        raise ValueError("Egress kind invalido")
    raw_items = approval[collection]
    if not isinstance(raw_items, (list, tuple)):
        raise ValueError(f"Egress {collection} invalido")
    if not minimum_items <= len(raw_items) <= 64:
        raise ValueError(f"Egress {collection} requiere {minimum_items}..64 items")
    try:
        artifact_conversation_id = protocol.validate_conversation_id(approval.get("conversation_id"))
    except ValueError as exc:
        raise ValueError("Egress sin conversation_id valido") from exc
    parsed_items = [_safe_egress_item(raw_item, conversation_id=artifact_conversation_id) for raw_item in raw_items]
    attachment_ids = [str(item["attachment_id"]) for item in parsed_items]
    if len(set(attachment_ids)) != len(attachment_ids):
        raise ValueError("Egress contiene attachment_id duplicado")
    preview: dict[str, Any] = {}
    for key, validator in (("provider", _safe_egress_label), ("model", _safe_egress_model)):
        top_level = validator(approval.get(key))
        if not top_level:
            raise ValueError(f"Egress sin {key}")
        _verify_optional_item_semantic(parsed_items, key, top_level)
        preview[key] = top_level
    for key in ("destination", "retention", "delivery"):
        if key == "destination":
            top_level = _safe_egress_destination(approval.get(key)) if key in approval else ""
        else:
            validator = _safe_egress_label if key == "retention" else _safe_egress_slug
            top_level = validator(approval.get(key)) if key in approval else ""
        if key in approval and not top_level:
            raise ValueError(f"Egress {key} invalido")
        if kind == "cloud_fallback" and not top_level:
            raise ValueError(f"Cloud fallback sin {key}")
        resolved = _resolve_item_semantic(parsed_items, key, top_level)
        preview[key] = resolved
        for item in parsed_items:
            item[key] = resolved
    attempt_id = _safe_egress_text(approval.get("attempt_id"), max_chars=128)
    try:
        preview["attempt_id"] = protocol.validate_operation_id(attempt_id)
    except ValueError as exc:
        raise ValueError("Egress sin attempt_id valido") from exc
    preview[collection] = parsed_items
    return preview


def _verify_optional_item_semantic(items: list[dict[str, Any]], key: str, expected: str) -> None:
    internal_key = f"_{key}"
    for item in items:
        item_value = item.pop(internal_key)
        if item_value is not None and item_value != expected:
            raise ValueError(f"Egress {key} no coincide con items")


def _resolve_item_semantic(items: list[dict[str, Any]], key: str, top_level: str) -> str:
    internal_key = f"_{key}"
    item_values = [item.pop(internal_key) for item in items]
    present = {str(value) for value in item_values if value is not None}
    if len(present) > 1:
        raise ValueError(f"Egress batch heterogeneo en {key}")
    if top_level:
        if present and present != {top_level}:
            raise ValueError(f"Egress {key} no coincide con items")
        return top_level
    if not items or any(value is None for value in item_values) or len(present) != 1:
        raise ValueError(f"Egress no puede derivar {key}")
    return present.pop()


def _safe_egress_item(value: object, *, conversation_id: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Item egress invalido")
    if "conversation_id" in value:
        try:
            item_conversation_id = protocol.validate_conversation_id(value.get("conversation_id"))
        except ValueError as exc:
            raise ValueError("Item egress conversation_id invalido") from exc
        if item_conversation_id != conversation_id:
            raise ValueError("Item egress pertenece a otra conversacion")
    try:
        attachment_id = protocol.validate_attachment_ids([value.get("attachment_id")])[0]
    except (ValueError, IndexError) as exc:
        raise ValueError("Item egress sin attachment_id") from exc
    item: dict[str, Any] = {"attachment_id": attachment_id}
    request_id = value.get("request_id")
    if isinstance(request_id, int) and not isinstance(request_id, bool) and 0 <= request_id <= (1 << 53) - 1:
        item["request_id"] = request_id
    elif isinstance(request_id, str):
        safe_request_id = _safe_egress_text(request_id, max_chars=128)
        try:
            item["request_id"] = protocol.validate_operation_id(safe_request_id)
        except ValueError as exc:
            raise ValueError("Item egress request_id invalido") from exc
    elif request_id is not None:
        raise ValueError("Item egress request_id invalido")
    display_name = _safe_egress_text(value.get("display_name"), max_chars=255, basename=True)
    if not display_name:
        raise ValueError("Item egress sin display_name")
    item["display_name"] = display_name
    size_bytes = value.get("size_bytes")
    if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or not 0 <= size_bytes <= (1 << 53) - 1:
        raise ValueError("Item egress size_bytes invalido")
    item["size_bytes"] = size_bytes
    validators = {
        "provider": _safe_egress_label,
        "model": _safe_egress_model,
        "destination": _safe_egress_destination,
        "retention": _safe_egress_label,
        "delivery": _safe_egress_slug,
    }
    for key, validator in validators.items():
        if key not in value:
            item[f"_{key}"] = None
            continue
        rendered = validator(value.get(key))
        if not rendered:
            raise ValueError(f"Item egress {key} invalido")
        item[f"_{key}"] = rendered
    media_type = _safe_egress_media_type(value.get("media_type"))
    if not media_type:
        raise ValueError("Item egress sin media_type")
    item["media_type"] = media_type
    content_digest = value.get("content_digest")
    sha256 = value.get("sha256")
    if content_digest is not None:
        if not isinstance(content_digest, str) or not re.fullmatch(r"[0-9A-Fa-f]{64}", content_digest.strip()):
            raise ValueError("Item egress content_digest invalido")
        digest = content_digest.strip().lower()
        if sha256 is not None and sha256 != "[REDACTED_TOKEN]":
            if not isinstance(sha256, str) or not re.fullmatch(r"[0-9A-Fa-f]{64}", sha256.strip()):
                raise ValueError("Item egress sha256 invalido")
            if sha256.strip().lower() != digest:
                raise ValueError("Item egress digest no coincide")
    else:
        if not isinstance(sha256, str) or not re.fullmatch(r"[0-9A-Fa-f]{64}", sha256.strip()):
            raise ValueError("Item egress sha256 invalido")
        digest = sha256.strip().lower()
    item["sha256"] = digest
    return item


def _safe_egress_text(value: object, *, max_chars: int, basename: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    rendered = value.strip()
    if not rendered or len(rendered) > max_chars:
        return ""
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in rendered):
        return ""
    if re.search(r"(?i)(?:\bbearer\b|\btoken\b|\bapi[_-]?key\b|\bsecret\b)", rendered):
        return ""
    if (
        "file://" in rendered.casefold()
        or "\\" in rendered
        or re.search(r"(?:^|\s)[A-Za-z]:/", rendered) is not None
        or re.search(r"(?:^|\s)/[^\s]", rendered) is not None
    ):
        return ""
    if basename and "/" in rendered:
        return ""
    if "://" in rendered:
        parsed = urlsplit(rendered)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or bool(parsed.query)
            or bool(parsed.fragment)
        ):
            return ""
    redacted = redact_sensitive_text(rendered, max_chars)
    return rendered if redacted == rendered else ""


def _safe_egress_label(value: object) -> str:
    rendered = _safe_egress_text(value, max_chars=200)
    if not rendered or not _is_letter_or_number(rendered[0]):
        return ""
    if any(not _is_letter_or_number(char) and char not in " ._-" for char in rendered[1:]):
        return ""
    return rendered


def _safe_egress_slug(value: object) -> str:
    rendered = _safe_egress_text(value, max_chars=64)
    if not rendered or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", rendered) is None:
        return ""
    return rendered


def _safe_egress_model(value: object) -> str:
    rendered = _safe_egress_text(value, max_chars=200)
    if (
        not rendered
        or "://" in rendered
        or ".." in rendered
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]*", rendered) is None
    ):
        return ""
    return rendered


def _safe_egress_media_type(value: object) -> str:
    rendered = _safe_egress_text(value, max_chars=200)
    if (
        not rendered
        or re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*",
            rendered,
        )
        is None
    ):
        return ""
    return rendered


def _is_letter_or_number(value: str) -> bool:
    return unicodedata.category(value).startswith(("L", "N"))


def _safe_egress_destination(value: object) -> str:
    """Valida un endpoint de proveedor sin aceptar rutas locales camufladas."""

    rendered = _safe_egress_text(value, max_chars=2048)
    if not rendered or any(marker in rendered for marker in ("%", "?", "#")):
        return ""
    try:
        parsed = urlsplit(rendered)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return ""
    if (
        not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        return ""

    host = hostname.casefold()
    loopback = host == "localhost"
    if not loopback:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            labels = host.split(".")
            if (
                len(labels) < 2
                or len(host) > 253
                or not any(char.isalpha() for char in labels[-1])
                or any(
                    not label or len(label) > 63 or re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) is None
                    for label in labels
                )
            ):
                return ""
        else:
            if not loopback:
                return ""
    if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
        return ""

    path = parsed.path
    if path in {"", "/"}:
        return rendered
    if "//" in path or not path.startswith("/"):
        return ""
    segments = path[1:].split("/")
    if not segments or re.fullmatch(r"(?:v[1-9][0-9]*|api)", segments[0]) is None:
        return ""
    if any(
        segment in {"", ".", ".."} or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._~-]*", segment) is None
        for segment in segments
    ):
        return ""
    return rendered


def _pending_summary(pending: Any, kind: str, *, fallback: str = "") -> str:
    for attr in ("summary", "title", "objective"):
        value = _field_str(pending, attr).strip()
        if value:
            return value
    if fallback.strip():
        return fallback.strip()
    return {
        "patch": "Cambios propuestos pendientes de aprobacion.",
        "action": "Accion pendiente de aprobacion.",
        "plan": "Plan pendiente de aprobacion.",
    }.get(kind, "Aprobacion pendiente.")


def _review_payload(
    pending: Any,
    *,
    engine: Any,
    artifacts: dict[str, Any],
    affected_paths: Iterable[Any],
) -> tuple[list[str], str]:
    files = _extract_files(pending, artifacts=artifacts, affected_paths=affected_paths)
    diff = _artifact_diff(artifacts) or _preview_pending_patch(pending, engine=engine)
    return files, redact_sensitive_text(diff, 20_000) if diff else ""


def _extract_files(pending: Any, *, artifacts: dict[str, Any], affected_paths: Iterable[Any]) -> list[str]:
    candidates: list[Any] = []
    paths = getattr(pending, "paths", None)
    if paths:
        candidates.extend(paths)
    if isinstance(pending, dict):
        candidates.extend(_paths_from_patch_dict(pending))
    candidates.extend(affected_paths)
    for key in ("files", "paths", "affected_paths", "selected_paths", "modified_paths"):
        value = artifacts.get(key)
        if isinstance(value, (list, tuple)):
            candidates.extend(value)
    diff_payload = artifacts.get("diff")
    if isinstance(diff_payload, dict):
        raw_files = diff_payload.get("files")
        if isinstance(raw_files, list):
            for item in raw_files:
                if isinstance(item, dict):
                    candidates.append(item.get("path"))
                else:
                    candidates.append(item)
    return _unique_strings((redact_sensitive_text(item) for item in candidates), limit=50)


def _paths_from_patch_dict(patch: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    raw_changes = patch.get("changes")
    if not isinstance(raw_changes, list):
        return paths
    for change in raw_changes:
        if not isinstance(change, dict):
            continue
        for key in ("path", "new_path"):
            value = str(change.get(key, "") or "").strip()
            if value:
                paths.append(value)
    return paths


def _artifact_diff(artifacts: dict[str, Any]) -> str:
    for key in ("safe_diff_patch", "patch_preview", "preview"):
        value = artifacts.get(key)
        if isinstance(value, str) and value.strip():
            return value
    diff_payload = artifacts.get("diff")
    if isinstance(diff_payload, str) and diff_payload.strip():
        return diff_payload
    if isinstance(diff_payload, dict):
        for key in ("safe_diff_patch", "patch", "preview", "hunks"):
            value = diff_payload.get(key)
            if isinstance(value, str) and value.strip():
                return value
        files = diff_payload.get("files")
        if isinstance(files, list):
            rendered: list[str] = []
            for item in files:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path", "") or "").strip()
                hunks = str(item.get("hunks", "") or "").strip()
                if hunks:
                    rendered.append(f"# {path}\n{hunks}" if path else hunks)
            if rendered:
                return "\n\n".join(rendered)
    return ""


def _preview_pending_patch(pending: Any, *, engine: Any) -> str:
    try:
        patch = (
            pending
            if isinstance(pending, PendingPatch)
            else PendingPatch.from_dict(pending if isinstance(pending, dict) else None)
        )
    except ValueError:
        return ""
    if patch is None:
        return ""
    patcher = getattr(engine, "patcher", None)
    preview = getattr(patcher, "preview", None)
    if not callable(preview):
        return ""
    try:
        return str(preview(patch, max_chars=20_000) or "")
    except Exception:  # noqa: BLE001 - el diff preview es accesorio; no rompe aprobacion
        return ""


def _field_str(source: Any, key: str) -> str:
    if isinstance(source, dict):
        return str(source.get(key, "") or "")
    return str(getattr(source, key, "") or "")


def _dict_payload(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _unique_strings(values: Iterable[Any], *, limit: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in values:
        value = str(item or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
        if len(out) >= limit:
            break
    return out


def _redact_value(value: Any) -> Any:
    """Redacta strings recursivamente dentro de listas/dicts."""

    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    return value


def _redact_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Redacta el snapshot de status (recursivo).

    ``get_status().to_dict()`` puede traer texto libre con secretos: ``last_error``
    crudo, pero tambien listas/dicts anidados (``mission_todos``, ``files_read``,
    ``active_plan``...). Sigue la misma politica que ``error``/``log``, ahora
    tambien en valores anidados.
    """

    return {key: _redact_value(value) for key, value in snapshot.items()}
