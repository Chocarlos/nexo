from __future__ import annotations

import re

from nexo.contracts import PendingPlan
from nexo.validator import ValidationResult


def append_validation_failure_diagnostic(response: str, validation: ValidationResult) -> str:
    diagnostic_lines = [
        "Validacion final: FAIL",
        *[f"- {issue}" for issue in validation.issues],
    ]
    if validation.guidance:
        diagnostic_lines.extend(["Guia pendiente:", *[f"- {item}" for item in validation.guidance]])
    return response.rstrip() + "\n\n" + "\n".join(diagnostic_lines)


def append_completion_checklist(response: str, checklist: tuple[str, ...]) -> str:
    if not checklist:
        return response
    rendered = "\n".join(f"- {item}" for item in checklist)
    return f"{response}\n\nChecklist de cumplimiento xhigh:\n{rendered}"


def render_pending_plan(pending_plan: PendingPlan) -> str:
    return f"Plan propuesto:\n{pending_plan.summary}\n\n¿Procedo con este plan? (Sí / ajusta el plan / cancela)"


def render_rejected_review_response(review_decision) -> str:
    notes = "\n".join(f"- {note}" for note in review_decision.notes[:6]) or "- Sin observaciones."
    validation_status = str(getattr(getattr(review_decision, "validation", None), "status", "") or "UNKNOWN")
    return (
        "La revision tecnica automatica rechazo la propuesta "
        f"(score={review_decision.score}/50).\n\n"
        f"Validacion final: {validation_status}\n\n"
        f"Observaciones:\n{notes}\n\n"
        "Por favor reformula tu solicitud con mas contexto o archivos especificos."
    )


def sanitize_review_response(response: str, allowed_paths: tuple[str, ...]) -> str:
    if not allowed_paths:
        return response
    normalized_allowed = {path.replace("\\", "/").lower().strip("/") for path in allowed_paths}
    lines = response.splitlines()
    sanitized: list[str] = []
    for line in lines:
        cited = re.findall(
            r"[\w./\\-]+\.(?:py|js|ts|tsx|jsx|json|yaml|yml|md|toml|txt|go|java|rs)(?::\d+)?",
            line,
        )
        if not cited:
            sanitized.append(line)
            continue
        all_ok = all(
            any(
                c.split(":")[0].replace("\\", "/").lower().strip("/") == allowed
                or allowed.endswith(c.split(":")[0].replace("\\", "/").lower().strip("/"))
                for allowed in normalized_allowed
            )
            for c in cited
        )
        if all_ok:
            sanitized.append(line)
    return "\n".join(sanitized)


def append_review_summary(response: str, review_decision) -> str:
    notes = "\n".join(f"- {note}" for note in review_decision.notes[:6]) or "- Sin observaciones."
    return (
        f"{response}\n\n"
        f"Revision tecnica automatica: {review_decision.status} "
        f"(score={review_decision.score}/50)\n"
        f"{notes}\n"
    )
