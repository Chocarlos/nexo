"""Adaptacion de resultados e identidad de confirmacion de herramientas."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nexo.conversation_paths import is_link_or_reparse_point
from nexo.conversation_scope import is_technical_nexo_path
from nexo.patcher import PendingPatch, RepoPatcher
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy, RiskClass
from nexo.shell_runner import PendingAction


def approval_risk_payload(pending: Any, engine: Any) -> dict[str, str]:
    """Presenta la decision real del servidor, nunca una etiqueta del modelo."""
    patcher = getattr(engine, "patcher", None)
    if isinstance(pending, dict) and "changes" in pending:
        try:
            pending = PendingPatch.from_dict(pending)
        except (ValueError, TypeError):
            return {}
    if isinstance(pending, PendingPatch) and isinstance(patcher, RepoPatcher):
        try:
            decision = patcher.assess(pending)
        except (ValueError, OSError):
            return {}
        risk, policy, reason = decision.risk_class.value, decision.confirmation_policy, decision.reason
    elif isinstance(pending, PendingAction):
        risk, policy, reason = pending.risk_class, pending.confirmation_policy, ""
    elif isinstance(pending, dict):
        risk, policy, reason = (
            pending.get("risk_class", ""),
            pending.get("confirmation_policy", ""),
            pending.get("risk_reason", ""),
        )
    else:
        return {}
    if (
        not isinstance(risk, str)
        or not isinstance(policy, str)
        or risk not in {item.value for item in RiskClass}
        or policy not in {"auto_approve", "confirm", "confirm_strict", "deny"}
    ):
        return {}
    level = "high" if policy in {"confirm_strict", "deny"} else "medium" if policy == "confirm" else "low"
    return {
        "risk_level": level,
        "risk_class": redact_sensitive_text(risk, 128),
        "risk_reason": redact_sensitive_text(reason, 1000),
    }


def result_payload(result: Any) -> dict[str, Any]:
    return {
        "status": result.status,
        "output": result.output,
        "artifacts": result.artifacts,
        "requires_approval": result.requires_approval,
        "blocked_reason": result.blocked_reason,
    }


def strict_confirmation(artifacts: dict[str, object]) -> bool:
    return bool(artifacts.get("strict", False)) or artifacts.get("confirmation_policy") == "confirm_strict"


def confirmation_token(
    name: str, args: dict[str, object], artifacts: dict[str, object], approval_id: str, strict: bool
) -> str:
    if not strict:
        return ""
    provided = artifacts.get("confirmation_token")
    if isinstance(provided, str) and provided:
        return provided
    path = str(artifacts.get("path", "") or args.get("path", "") or args.get("destination", "") or "").strip()
    return f"{name} {path or approval_id}"


def scope_change_path(raw: object, data_root: Path | None) -> Path:
    """Valida la ruta literal en ambas fases y liga el grant a su destino."""
    if not isinstance(raw, str) or not raw or not raw.isprintable():
        raise ValueError("Ruta de carpeta invalida")
    path = Path(raw).expanduser()
    if not path.is_absolute() or path == path.parent or ".." in path.parts or path.drive.startswith(("\\\\", "//")):
        raise ValueError("Selecciona una carpeta local absoluta sin rutas ascendentes ni raices de volumen")
    if any(is_link_or_reparse_point(part) for part in (path, *path.parents)):
        raise ValueError("La ruta contiene un enlace o punto de reanalisis")
    if not path.is_dir():
        raise ValueError("La carpeta no existe o no esta disponible")
    candidate = path.resolve(strict=True)
    # Las reglas de riesgo usan rutas relativas. Revisar los sufijos permite
    # detectar directorios tecnicos anidados sin depender de la raiz actual.
    parts = candidate.parts[1:]
    if is_technical_nexo_path(candidate, data_root=data_root) or any(
        ProjectRiskPolicy.is_sensitive_path("/".join(parts[index:]))
        or parts[index].casefold() in {".git", ".ssh", ".gnupg", ".aws"}
        for index in range(len(parts))
    ):
        raise ValueError("La carpeta pertenece a una ruta sensible")
    return candidate
