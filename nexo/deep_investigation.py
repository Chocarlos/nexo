from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from nexo.validator import ValidationResult

DEEP_INVESTIGATION_QUERY_SIGNALS = (
    "revisar todo",
    "sin romper nada",
    "dejar impecable",
    "maximo esfuerzo",
    "máximo esfuerzo",
    "refactor",
    "arquitectura",
    "multiarchivo",
    "bug recurrente",
    "fallo de tests",
    "runtime",
    "pipeline",
    "router",
    "validator",
    "agent_runtime",
    "response_cycle",
    "patcher",
    "memoria",
    "memory",
    "rag",
    "seguridad",
    "autonomia",
    "autonomía",
)

WEAK_DEEP_INVESTIGATION_MARKERS = (
    "runtime",
    "pipeline",
    "router",
    "validator",
    "agent_runtime",
    "response_cycle",
    "patcher",
    "memoria",
    "memory",
    "rag",
    "seguridad",
    "autonomia",
    "autonomía",
)

SENSITIVE_RUNTIME_MARKERS = (
    "agent_runtime",
    "response_cycle",
    "pipeline",
    "router",
    "validator",
    "patcher",
    "model_caller",
    "retrieval",
    "memory",
    "operational_memory",
    "autonomy",
    "review_agent",
)

PATCH_ROUTE_REASONS = {
    "fix_request",
    "stack_trace_o_error",
    "code_edit",
    "generate_module",
    "refactor_global",
}


@dataclass(frozen=True)
class AdversarialReviewResult:
    status: str
    issues: tuple[str, ...] = ()
    guidance: tuple[str, ...] = ()
    checklist: tuple[str, ...] = ()


@dataclass
class EvidenceLedger:
    objective: str
    inspected_files: list[str] = field(default_factory=list)
    searched_terms: list[str] = field(default_factory=list)
    relevant_symbols: list[str] = field(default_factory=list)
    hypotheses: list[str] = field(default_factory=list)
    rejected_hypotheses: list[str] = field(default_factory=list)
    confirmed_findings: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    validation_steps: list[str] = field(default_factory=list)
    unresolved_questions: list[str] = field(default_factory=list)
    confidence: float | None = None
    test_mapping: list[str] = field(default_factory=list)
    architecture_constraints: list[str] = field(default_factory=list)
    repair_attempts: list[str] = field(default_factory=list)
    final_checklist: list[str] = field(default_factory=list)

    def add_inspected_file(self, path: str, *, limit: int = 32) -> None:
        _append_unique(self.inspected_files, _normalize_path(path), limit=limit)

    def add_search_term(self, term: str, *, limit: int = 16) -> None:
        cleaned = " ".join(str(term).split())
        if cleaned:
            _append_unique(self.searched_terms, cleaned, limit=limit)

    def add_symbol(self, symbol: str, *, limit: int = 16) -> None:
        cleaned = symbol.strip()
        if cleaned:
            _append_unique(self.relevant_symbols, cleaned, limit=limit)

    def add_hypothesis(self, hypothesis: str, *, limit: int = 8) -> None:
        cleaned = " ".join(hypothesis.split())
        if cleaned:
            _append_unique(self.hypotheses, cleaned, limit=limit)

    def reject_hypothesis(self, hypothesis: str, *, limit: int = 8) -> None:
        cleaned = " ".join(hypothesis.split())
        if cleaned:
            _append_unique(self.rejected_hypotheses, cleaned, limit=limit)

    def confirm_finding(self, finding: str, *, limit: int = 16) -> None:
        cleaned = " ".join(finding.split())
        if cleaned:
            _append_unique(self.confirmed_findings, cleaned, limit=limit)

    def add_risk(self, risk: str, *, limit: int = 16) -> None:
        cleaned = " ".join(risk.split())
        if cleaned:
            _append_unique(self.risks, cleaned, limit=limit)

    def add_validation_step(self, step: str, *, limit: int = 16) -> None:
        cleaned = " ".join(step.split())
        if cleaned:
            _append_unique(self.validation_steps, cleaned, limit=limit)

    def add_question(self, question: str, *, limit: int = 8) -> None:
        cleaned = " ".join(question.split())
        if cleaned:
            _append_unique(self.unresolved_questions, cleaned, limit=limit)

    def add_test_mapping(self, item: str, *, limit: int = 12) -> None:
        cleaned = " ".join(item.split())
        if cleaned:
            _append_unique(self.test_mapping, cleaned, limit=limit)

    def add_architecture_constraint(self, item: str, *, limit: int = 12) -> None:
        cleaned = " ".join(item.split())
        if cleaned:
            _append_unique(self.architecture_constraints, cleaned, limit=limit)

    def add_repair_attempt(self, item: str, *, limit: int = 8) -> None:
        cleaned = " ".join(item.split())
        if cleaned:
            _append_unique(self.repair_attempts, cleaned, limit=limit)

    def set_confidence(self, value: float | None) -> None:
        if value is None:
            self.confidence = None
            return
        self.confidence = max(0.0, min(1.0, float(value)))

    def set_final_checklist(self, items: tuple[str, ...]) -> None:
        self.final_checklist = []
        for item in items:
            cleaned = " ".join(str(item).split())
            if cleaned:
                self.final_checklist.append(cleaned)

    def to_dict(self) -> dict[str, object]:
        return {
            "objective": self.objective,
            "inspected_files": list(self.inspected_files),
            "searched_terms": list(self.searched_terms),
            "relevant_symbols": list(self.relevant_symbols),
            "hypotheses": list(self.hypotheses),
            "rejected_hypotheses": list(self.rejected_hypotheses),
            "confirmed_findings": list(self.confirmed_findings),
            "risks": list(self.risks),
            "validation_steps": list(self.validation_steps),
            "unresolved_questions": list(self.unresolved_questions),
            "confidence": self.confidence,
            "test_mapping": list(self.test_mapping),
            "architecture_constraints": list(self.architecture_constraints),
            "repair_attempts": list(self.repair_attempts),
            "final_checklist": list(self.final_checklist),
        }

    def render_context(self, *, max_items: int = 6) -> str:
        sections: list[str] = [f"Objetivo investigado: {self.objective}"]
        _append_section(sections, "Archivos inspeccionados", self.inspected_files, max_items=max_items)
        _append_section(sections, "Terminos buscados", self.searched_terms, max_items=max_items)
        _append_section(sections, "Simbolos relevantes", self.relevant_symbols, max_items=max_items)
        _append_section(sections, "Hipotesis activas", self.hypotheses, max_items=max_items)
        _append_section(sections, "Hallazgos confirmados", self.confirmed_findings, max_items=max_items)
        _append_section(sections, "Mapeo de tests", self.test_mapping, max_items=max_items)
        _append_section(sections, "Restricciones arquitectonicas", self.architecture_constraints, max_items=max_items)
        _append_section(sections, "Riesgos", self.risks, max_items=max_items)
        _append_section(sections, "Pasos de validacion", self.validation_steps, max_items=max_items)
        if self.confidence is not None:
            sections.append(f"Confianza estimada: {self.confidence:.2f}")
        if self.unresolved_questions:
            _append_section(sections, "Preguntas abiertas", self.unresolved_questions, max_items=max_items)
        if self.final_checklist:
            _append_section(sections, "Checklist final", self.final_checklist, max_items=max_items)
        return "\n".join(sections)


def seed_evidence_ledger(
    *,
    objective: str,
    query: str,
    interpretation_kind: str,
    target_paths: tuple[str, ...],
    reference_paths: tuple[str, ...],
    output_paths: tuple[str, ...],
    risk_paths: tuple[str, ...],
    max_evidence_items: int,
) -> EvidenceLedger:
    ledger = EvidenceLedger(objective=objective)
    for term in extract_search_terms(query)[: min(10, max_evidence_items)]:
        ledger.add_search_term(term, limit=max_evidence_items)
    for symbol in infer_relevant_symbols(query)[: min(10, max_evidence_items)]:
        ledger.add_symbol(symbol, limit=max_evidence_items)
    for hypothesis in initial_hypotheses(
        interpretation_kind=interpretation_kind,
        target_paths=target_paths,
        reference_paths=reference_paths,
        output_paths=output_paths,
        risk_paths=risk_paths,
    )[:4]:
        ledger.add_hypothesis(hypothesis, limit=max(4, max_evidence_items // 3))
    for constraint in architecture_constraints_for_paths((*target_paths, *reference_paths, *output_paths, *risk_paths))[
        :4
    ]:
        ledger.add_architecture_constraint(constraint, limit=max(4, max_evidence_items // 3))
    return ledger


def extract_search_terms(query: str) -> list[str]:
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_./:-]{2,}", query)
    ordered: list[str] = []
    for token in tokens:
        lowered = token.lower().strip()
        if lowered in {"para", "este", "esta", "todo", "toda", "sobre", "nexo"}:
            continue
        if lowered not in ordered:
            ordered.append(lowered)
    return ordered


def infer_relevant_symbols(query: str) -> list[str]:
    symbols: list[str] = []
    for match in re.findall(r"[\w./\\-]+\.(?:py|js|ts|tsx|jsx|json|yaml|yml|md|toml|txt|go|java|rs)", query):
        cleaned = _normalize_path(match)
        if cleaned not in symbols:
            symbols.append(cleaned)
    for match in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", query):
        if (
            match.lower() in {"router", "pipeline", "validator", "runtime", "patcher", "memory"}
            and match not in symbols
        ):
            symbols.append(match)
    return symbols


def initial_hypotheses(
    *,
    interpretation_kind: str,
    target_paths: tuple[str, ...],
    reference_paths: tuple[str, ...],
    output_paths: tuple[str, ...],
    risk_paths: tuple[str, ...],
) -> tuple[str, ...]:
    paths = tuple(
        dict.fromkeys(_normalize_path(path) for path in [*target_paths, *reference_paths, *output_paths] if path)
    )
    hints = ", ".join(paths[:3]) or "los modulos objetivo"
    hypotheses: list[str] = []
    if interpretation_kind == "debug_fix":
        hypotheses.append(f"La causa raiz probablemente vive en {hints} o en una dependencia local inmediata.")
        hypotheses.append("Un test cercano o un contrato compartido deberia confirmar el comportamiento esperado.")
    elif interpretation_kind in {"code_edit", "refactor_global"}:
        hypotheses.append(f"El cambio puede estar limitado por contratos compartidos visibles desde {hints}.")
        hypotheses.append("Las dependencias transitivas y tests vecinos deberian delimitar el impacto aceptable.")
    elif interpretation_kind == "review":
        hypotheses.append(
            "Los mayores riesgos suelen estar en archivos recientes, sensibles o con historial de fallos."
        )
        hypotheses.append("La ausencia de validacion cercana puede ser mas importante que el estilo superficial.")
    elif interpretation_kind == "generate_module":
        hypotheses.append(f"Las convenciones del modulo nuevo deberian inferirse desde {hints}.")
        hypotheses.append("Los tests del area y los imports locales marcaran la integracion correcta.")
    else:
        hypotheses.append(
            "La respuesta fiable depende de leer primero los archivos y contratos mas cercanos al objetivo."
        )
    if risk_paths:
        hypotheses.append("El historial de riesgo del modulo puede revelar regresiones o dependencias ocultas.")
    return tuple(dict.fromkeys(hypotheses))


def architecture_constraints_for_paths(paths: tuple[str, ...]) -> tuple[str, ...]:
    constraints: list[str] = []
    normalized_paths = tuple(dict.fromkeys(_normalize_path(path) for path in paths if path))
    if any(is_sensitive_runtime_path(path) for path in normalized_paths):
        constraints.append("Mantener compatibilidad con el runtime agentic y los contratos internos existentes.")
    if any("model" in path or "router" in path for path in normalized_paths):
        constraints.append("No romper el modo local-first ni el fallback cloud cuando exista configurado.")
    if any(path.endswith("/__init__.py") or path.endswith(".py") for path in normalized_paths):
        constraints.append("Preservar imports locales y la estructura actual del paquete.")
    return tuple(dict.fromkeys(constraints))


def has_deep_investigation_signal(text: str) -> bool:
    lowered = text.lower()
    if any(
        signal in lowered
        for signal in DEEP_INVESTIGATION_QUERY_SIGNALS
        if signal not in WEAK_DEEP_INVESTIGATION_MARKERS
    ):
        return True
    weak_hits = sum(1 for signal in WEAK_DEEP_INVESTIGATION_MARKERS if signal in lowered)
    if weak_hits >= 2:
        return True
    return weak_hits >= 1 and any(
        cue in lowered
        for cue in (
            "todo",
            "completo",
            "arquitectura",
            "refactor",
            "riesgo",
            "sin romper nada",
            "fallo de tests",
            "bug recurrente",
        )
    )


def is_sensitive_runtime_path(path: str) -> bool:
    normalized = _normalize_path(path)
    name = PurePosixPath(normalized).name
    stem = name.rsplit(".", 1)[0]
    return any(marker in normalized or marker == stem for marker in SENSITIVE_RUNTIME_MARKERS)


def build_completion_checklist(
    *,
    ledger: EvidenceLedger,
    validation: ValidationResult,
    adversarial: AdversarialReviewResult | None,
    requires_hypothesis_pass: bool,
    requires_test_mapping: bool,
    pending_patch_paths: tuple[str, ...],
) -> tuple[str, ...]:
    checklist = [
        f"Problema mapeado: {'OK' if ledger.objective else 'PENDIENTE'}",
        f"Exploracion del repo: {'OK' if ledger.inspected_files else 'PENDIENTE'}",
        (
            f"Hipotesis tecnicas: {'OK' if ledger.hypotheses else 'PENDIENTE'}"
            if requires_hypothesis_pass
            else "Hipotesis tecnicas: NO APLICA"
        ),
        (
            f"Mapeo de tests: {'OK' if ledger.test_mapping else 'PENDIENTE'}"
            if requires_test_mapping
            else "Mapeo de tests: NO APLICA"
        ),
        f"Validacion final: {validation.status}",
        (
            f"Revision adversarial: {adversarial.status}"
            if adversarial is not None
            else "Revision adversarial: PENDIENTE"
        ),
        (
            f"Salida preparada: patch pendiente sobre {', '.join(pending_patch_paths[:3])}"
            if pending_patch_paths
            else "Salida preparada: respuesta final sin patch pendiente"
        ),
    ]
    return tuple(checklist)


def run_adversarial_review(
    *,
    route_reason: str,
    response: str,
    validation: ValidationResult,
    retrieval_paths: tuple[str, ...],
    ledger: EvidenceLedger,
    pending_patch_paths: tuple[str, ...],
    cloud_fallback_configured: bool,
) -> AdversarialReviewResult:
    issues: list[str] = []
    guidance: list[str] = []
    checklist = [
        "Supuestos revisados",
        "Cobertura de archivos relevantes revisada",
        "Riesgo de regresion revisado",
        "Compatibilidad local/cloud revisada",
    ]
    lowered_response = response.lower()
    critical_count = 0

    if not ledger.inspected_files:
        issues.append("La investigacion xhigh no registro archivos inspeccionados antes del cierre.")
        guidance.append("Lee al menos los archivos objetivo o dependencias directas antes de concluir.")
        critical_count += 1
    if not ledger.hypotheses:
        issues.append("El pase de hipotesis obligatorio de xhigh no quedo registrado.")
        guidance.append("Formula y contrasta hipotesis tecnicas concisas antes de cerrar.")
        critical_count += 1
    if route_reason in PATCH_ROUTE_REASONS and not ledger.test_mapping:
        issues.append("Falta mapeo de tests o validacion focalizada para una tarea con cambio de codigo.")
        guidance.append("Relaciona el cambio con tests vecinos, pasos de validacion o una ausencia justificada.")
    if pending_patch_paths and any(is_sensitive_runtime_path(path) for path in pending_patch_paths):
        if not ledger.architecture_constraints:
            issues.append("El cambio toca modulos sensibles sin registrar restricciones arquitectonicas.")
            guidance.append(
                "Explicita compatibilidad con runtime, router, validator o fallback cloud segun corresponda."
            )
            critical_count += 1
        if not cloud_fallback_configured:
            guidance.append("No hay cloud fallback disponible; prioriza contexto compacto y compatibilidad offline.")
    if (
        route_reason in PATCH_ROUTE_REASONS
        and "causa raiz" not in lowered_response
        and "root cause" not in lowered_response
    ):
        guidance.append("Explicita si el cambio ataca la causa raiz o solo el sintoma observado.")
    if retrieval_paths and not pending_patch_paths and not any(path in response for path in retrieval_paths[:3]):
        guidance.append("Cita al menos una ruta concreta de la evidencia recuperada en la respuesta final.")
    if ledger.unresolved_questions and validation.status == "PASS":
        issues.append("Quedaron preguntas abiertas que deberian resolverse o declararse como bloqueo verificable.")
        guidance.append("Cierra las dudas pendientes o reportalas explicitamente como limitacion real.")
    if validation.status == "FAIL":
        issues.append("La validacion ya detecto un FAIL verificable; no se puede declarar exito.")
        critical_count += 1

    issues = list(dict.fromkeys(issues))
    guidance = list(dict.fromkeys(guidance))
    if not issues:
        status = "PASS"
    elif critical_count >= 2 or validation.status == "FAIL":
        status = "FAIL"
    else:
        status = "REVISE"
    return AdversarialReviewResult(
        status=status,
        issues=tuple(issues),
        guidance=tuple(guidance),
        checklist=tuple(checklist),
    )


def _append_unique(bucket: list[str], value: str, *, limit: int) -> None:
    if not value or value in bucket:
        return
    if len(bucket) >= max(1, limit):
        return
    bucket.append(value)


def _append_section(sections: list[str], title: str, items: list[str], *, max_items: int) -> None:
    if not items:
        return
    rendered = ", ".join(items[:max_items])
    if len(items) > max_items:
        rendered += f", ... (+{len(items) - max_items})"
    sections.append(f"{title}: {rendered}")


def _normalize_path(path: str) -> str:
    return path.replace("\\", "/").strip().strip("/")
