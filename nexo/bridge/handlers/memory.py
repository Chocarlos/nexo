"""Memoria y conocimiento: ``memory.get`` -> ``memory.snapshot`` (feature ``memory_view``).

Solo lectura y solo de fuentes reales del engine de la conversacion: ``OperationalMemory``
(patrones de fallo y reparacion y preferencias operativas), el riesgo aprendido por modulo
del ``LearningProfile``, el estado del planificador de Auto Dream y las estadisticas del
indice del proyecto (inventario y embeddings). Lo que no existe sale como ``available=false``
con su motivo, nunca con cifras por defecto. Texto redactado y acotado.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.redaction import redact_sensitive_text

MAX_PATTERNS = 30
MAX_RISK = 30


def _text(value: object, limit: int = 300) -> str:
    return redact_sensitive_text(str(value or ""), limit)


def _unit(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))


def _operational(engine: Any) -> dict[str, Any]:
    memory = getattr(getattr(engine, "agent_runtime", None), "operational_memory", None)
    if memory is None:
        return {"available": False, "failures": [], "repairs": [], "preferences": []}
    snapshot = memory.snapshot()
    failures = [
        {
            "module": _text(item.module_path, 600),
            "signature": _text(item.error_signature, 300),
            "fix": _text(item.successful_fix_summary, 300) or None,
            "confidence": round(_unit(item.confidence), 3),
            "observations": int(item.observed_count),
            "stable": bool(item.stable),
            "last_seen": _text(item.last_seen, 40),
        }
        for item in snapshot.failure_patterns
        if item.status == "active"
    ][:MAX_PATTERNS]
    repairs = [
        {
            "module": _text(item.module_path, 600),
            "change": _text(item.change_type, 200),
            "tests_passed": bool(item.tests_passed),
            "confidence": round(_unit(item.confidence), 3),
            "observations": int(item.observed_count),
            "last_seen": _text(item.last_seen, 40),
        }
        for item in snapshot.repair_patterns
        if item.status == "active"
    ][:MAX_PATTERNS]
    prefs = snapshot.preferences
    preferences = [
        {"key": key, "value": _text(value, 120)}
        for key, value in (
            ("effort", prefs.preferred_effort),
            ("model", prefs.preferred_model_alias),
            ("validation", prefs.preferred_validation_depth),
            ("context", ", ".join(prefs.preferred_context_windows)),
        )
        if value
    ]
    return {"available": True, "failures": failures, "repairs": repairs, "preferences": preferences}


def _risk(engine: Any) -> list[dict[str, Any]]:
    profile = getattr(engine, "learning_profile", None)
    scores = getattr(profile, "module_risk_scores", None)
    if not isinstance(scores, Mapping):
        return []
    ranked = sorted(((str(path), _unit(score)) for path, score in scores.items()), key=lambda item: (-item[1], item[0]))
    return [{"module": _text(path, 600), "score": round(score, 3)} for path, score in ranked[:MAX_RISK]]


def _dream(engine: Any) -> dict[str, Any]:
    snapshot_for = getattr(engine, "_dream_status_snapshot", None)
    if not callable(snapshot_for):
        return {
            "available": False,
            "due": False,
            "last_dream_at": None,
            "seconds_until_due": None,
            "turns_until_due": None,
            "reasons": [],
        }
    status = snapshot_for()
    if not isinstance(status, Mapping):
        raise ValueError("El scheduler no devolvio un estado valido")
    seconds = status.get("seconds_until_due")
    turns = status.get("turns_until_due")
    reasons = status.get("reasons")
    return {
        "available": True,
        "due": bool(status.get("due")),
        "last_dream_at": _text(status.get("last_dream_at"), 40) or None,
        "seconds_until_due": seconds if type(seconds) is int and seconds >= 0 else None,
        "turns_until_due": turns if type(turns) is int and turns >= 0 else None,
        "reasons": [_text(item, 120) for item in reasons[:5]] if isinstance(reasons, list) else [],
    }


def _index(engine: Any) -> dict[str, Any]:
    store = getattr(engine, "embedding_store", None)
    status = store.status() if store is not None else None
    semantic = {
        "semantic_search": bool(status and status.available),
        "embedding_backend": _text(status.backend, 60) if status else None,
    }
    inventory = getattr(engine, "inventory", None)
    if inventory is None:
        return {
            "available": False,
            "file_count": 0,
            "chunk_count": 0,
            "updated_at": None,
            "truncated": False,
            **semantic,
        }
    index = inventory.snapshot  # propiedad de ProjectInventory: el indice vigente en memoria
    return {
        # Un inventario aun no indexado existe pero vacio: no se presenta como indice disponible.
        "available": bool(index.last_indexed),
        "file_count": len(index.files),
        "chunk_count": sum(len(entry.chunk_refs) for entry in index.files),
        "updated_at": _text(index.last_indexed, 40) or None,
        "truncated": bool(index.index_truncated),
        **semantic,
    }


def build_memory_snapshot(context: RequestContext) -> dict[str, Any]:
    engine = context.session().engine
    return {
        "operational": _operational(engine),
        "risk": _risk(engine),
        "dream": _dream(engine),
        "index": _index(engine),
    }


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            if set(request) - {"type", "id", "conversation_id"}:
                raise ValueError("Campos de memoria no admitidos")
            context.emit(
                {
                    "type": "memory.snapshot",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "memory": build_memory_snapshot(context),
                }
            )
        except Exception as exc:  # noqa: BLE001 - frontera de transporte, correlada y redactada
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.MEMORY_VIEW_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"memory_view": 1} if all(registry.get(name) is handle for name in handlers()) else {}
