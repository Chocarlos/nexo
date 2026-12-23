"""Diagnostico: estado del producto, doctor y product-check (feature ``diagnostics_view``).

``diagnostics.get`` responde ``diagnostics.snapshot`` con datos reales y baratos: version de
Nexo y del protocolo, carpetas del proyecto, licencia (``default_license_service``), aislamiento
del ``SafeShellRunner`` del engine y si la API local escucha en loopback. Las actualizaciones se
informan solo con la version instalada: comprobar y aplicar pertenecen al servicio del updater
y no se simulan aqui.

``diagnostics.run`` ejecuta ``doctor`` (``DoctorRunner`` con el contexto del engine, como
``/doctor``) o ``product`` (``run_product_check`` con ese informe del doctor) en el worker de la
conversacion. Cada check sale como ``diagnostics.progress`` y el resultado como
``diagnostics.report``. El product-check escribe sus artefactos en la carpeta de datos del
proyecto, nunca dentro del proyecto. Todo texto va redactado y acotado.
"""

from __future__ import annotations

import socket
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.diagnostics_actions import perform
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.redaction import redact_sensitive_text

API_HOST = "127.0.0.1"
API_PORT = 7654
MAX_CHECKS = 80


def _text(value: object, limit: int = 300) -> str:
    return redact_sensitive_text(str(value or ""), limit)


def _license() -> dict[str, Any]:
    from nexo.licensing import default_license_service

    status = default_license_service().status().to_dict()
    raw_enforcement = status.get("enforcement")
    enforcement = raw_enforcement if isinstance(raw_enforcement, dict) else {}
    return {
        "edition": _text(status.get("effective_edition") or status.get("edition"), 40),
        "status": _text(status.get("status"), 40),
        "source": _text(status.get("source"), 60),
        "expires_at": _text(status.get("expires_at"), 40) or None,
        "degraded_to_free": bool(status.get("degraded_to_free")),
        "enforcement": _text(enforcement.get("mode"), 40) or None,
    }


def _isolation(engine: Any) -> dict[str, Any]:
    runner = getattr(engine, "shell_runner", None)
    # No bloquea esperando a Docker/WSL2 cuando el sondeo en segundo plano sigue activo:
    # `diagnostics.get` debe responder de inmediato igual que `isolation.get`.
    if runner is not None and getattr(runner, "isolation_if_known", False) is None:
        resolve = getattr(runner, "resolve_isolation_in_background", None)
        if callable(resolve):
            resolve()
        risk_profile = _text(getattr(getattr(runner, "risk_policy", None), "risk_profile", "") or "default", 60)
        return {
            "available": False,
            "kind": "unknown",
            "provider": "unknown",
            "real": False,
            "reason": "detecting",
            "risk_profile": risk_profile or None,
        }
    status_for = getattr(runner, "isolation_status", None)
    if not callable(status_for):
        return {
            "available": False,
            "kind": "none",
            "provider": "none",
            "real": False,
            "reason": "runner_unavailable",
            "risk_profile": None,
        }
    status = status_for()
    if not isinstance(status, Mapping):
        raise ValueError("El runner no devolvio un estado de aislamiento valido")
    return {
        "available": bool(status.get("available")),
        "kind": _text(status.get("kind"), 40),
        "provider": _text(status.get("provider"), 40),
        "real": bool(status.get("fs_isolated")) and bool(status.get("net_isolated")),
        "reason": _text(status.get("reason"), 300) or None,
        "risk_profile": _text(status.get("risk_profile"), 60) or None,
    }


def _api_listening() -> bool:
    try:
        with socket.create_connection((API_HOST, API_PORT), timeout=0.3):
            return True
    except OSError:
        return False


def build_diagnostics_snapshot(context: RequestContext) -> dict[str, Any]:
    import nexo

    engine = context.session().engine
    profile = engine.project_context.profile
    return {
        "nexo_version": _text(getattr(nexo, "__version__", ""), 40),
        "protocol_version": protocol.PROTOCOL_VERSION,
        "project_root": _text(Path(profile.root_path).resolve(), 600),
        "data_dir": _text(profile.data_dir, 600),
        "license": _license(),
        "isolation": _isolation(engine),
        "api": {"host": API_HOST, "port": API_PORT, "listening": _api_listening()},
        "updates": {"current_version": _text(getattr(nexo, "__version__", ""), 40), "check_available": False},
    }


def _check_row(check: Any) -> dict[str, Any]:
    return {
        "name": _text(check.name, 120),
        "status": _text(check.status, 20),
        "message": _text(check.message, 500),
        "detail": _text(check.detail, 800) or None,
        "optional": bool(getattr(check, "optional", False)),
    }


def _doctor(engine: Any, on_check: Any) -> Any:
    from nexo.doctor import DoctorRunner

    profile = engine.project_context.profile
    graph = getattr(engine, "code_graph", None)
    try:
        graph_snapshot = graph.stats() if graph is not None else None
    except Exception:  # noqa: BLE001 - el grafo nunca rompe el doctor (mismo criterio que /doctor)
        graph_snapshot = None
    return DoctorRunner(
        workspace=profile.root_path,
        data_dir=profile.data_dir,
        model_registry=getattr(engine, "model_registry", None),
        provider_registry=getattr(engine, "provider_registry", None),
        tool_registry=getattr(engine, "tool_registry", None),
        tool_evidence_ledger=getattr(engine, "tool_evidence_ledger", None),
        graph_snapshot=graph_snapshot,
        conversation_scope=getattr(engine, "conversation_scope", None),
    ).run(on_check=on_check)


def _run(context: RequestContext, check: str) -> dict[str, Any]:
    engine = context.session().engine

    def progress(item: Any) -> None:
        context.emit(
            {
                "type": "diagnostics.progress",
                "id": context.request_id,
                "conversation_id": context.conversation_id,
                "check": _check_row(item),
            }
        )

    doctor_report = _doctor(engine, progress if check == "doctor" else None)
    if check == "doctor":
        payload = doctor_report.to_dict()
        return {
            "kind": "doctor",
            "status": _text(payload.get("status"), 20),
            "checks": [_check_row(item) for item in doctor_report.checks[:MAX_CHECKS]],
            "json_path": None,
            "markdown_path": None,
        }
    from nexo.beta_readiness import run_product_check

    profile = engine.project_context.profile
    report = run_product_check(
        project_root=Path(profile.root_path),
        data_dir=Path(profile.data_dir),
        out_dir=Path(profile.data_dir) / "product-check",
        doctor_report=doctor_report,
    )
    for item in report.checks[:MAX_CHECKS]:
        progress(item)
    payload = report.to_dict()
    return {
        "kind": "product",
        "status": _text(payload.get("status"), 20),
        "checks": [_check_row(item) for item in report.checks[:MAX_CHECKS]],
        "json_path": _text(report.json_path, 600) or None,
        "markdown_path": _text(report.markdown_path, 600) or None,
    }


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            if context.request_type == "diagnostics.action":
                context.emit(
                    {
                        "type": "diagnostics.action.result",
                        "id": context.request_id,
                        "conversation_id": context.conversation_id,
                        "result": perform(context, dict(request)),
                    }
                )
                return
            allowed = {"type", "id", "conversation_id"}
            if context.request_type == "diagnostics.run":
                allowed.add("check")
                if request.get("check") not in {"doctor", "product"}:
                    raise ValueError("check debe ser doctor o product")
            if set(request) - allowed:
                raise ValueError("Campos de diagnostico no admitidos")
            if context.request_type == "diagnostics.run":
                context.emit(
                    {
                        "type": "diagnostics.report",
                        "id": context.request_id,
                        "conversation_id": context.conversation_id,
                        "report": _run(context, str(request["check"])),
                    }
                )
                return
            context.emit(
                {
                    "type": "diagnostics.snapshot",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "diagnostics": build_diagnostics_snapshot(context),
                }
            )
        except Exception as exc:  # noqa: BLE001 - frontera de transporte, correlada y redactada
            # License documents are secret input. Exception text may quote their
            # values, so maintenance failures expose only a stable, safe class.
            detail = (
                f"{type(exc).__name__}"
                if context.request_type == "diagnostics.action"
                else f"{type(exc).__name__}: {exc}"
            )
            context.emit(
                events.error(
                    f"{context.request_type}: {detail}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.DIAGNOSTICS_VIEW_REQUEST_TYPES | protocol.DIAGNOSTICS_ACTION_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return (
        {"diagnostics_view": 1, "diagnostics_actions": 1}
        if all(registry.get(name) is handle for name in handlers())
        else {}
    )
