from __future__ import annotations

from dataclasses import dataclass, field

from nexo.activity import ActivityLogger
from nexo.contracts import PendingPlan, PipelineSubtask
from nexo.pipeline_types import GatheredFile, PipelineInterpretation, PipelinePlan
from nexo.router import RouteDecision
from nexo.surgical_edits import SURGICAL_FORMAT_HINT


@dataclass
class PlanEngine:
    activity_logger: ActivityLogger
    _plan_approval_counts: dict[str, int] = field(default_factory=dict, repr=False)

    def plan_subtasks(self, interpretation: PipelineInterpretation) -> tuple[PipelineSubtask, ...]:
        if interpretation.kind == "generate_module":
            return (
                PipelineSubtask("inspect_targets", "Leer archivos de referencia y salidas solicitadas."),
                PipelineSubtask(
                    "infer_conventions", "Inferir convenciones del repo desde referencias o archivos hermanos."
                ),
                PipelineSubtask("prepare_patch", "Entregar el modulo completo listo para patcher."),
                PipelineSubtask("validate_output", "Dejar la salida lista para validacion post-respuesta."),
            )
        if interpretation.kind == "debug_fix":
            return (
                PipelineSubtask("locate_failure", "Localizar el archivo o modulo afectado."),
                PipelineSubtask("expand_dependencies", "Rastrear dependencias y tests cercanos."),
                PipelineSubtask("prepare_patch", "Preparar un fix quirurgico (SEARCH/REPLACE) aplicable por patcher."),
                PipelineSubtask("validate_output", "Dejar el diagnostico y el fix listos para validacion."),
            )
        if interpretation.kind == "code_edit":
            return (
                PipelineSubtask("inspect_targets", "Leer los archivos objetivo."),
                PipelineSubtask("expand_dependencies", "Ampliar contexto con dependencias locales relevantes."),
                PipelineSubtask("prepare_patch", "Preparar cambios quirurgicos SEARCH/REPLACE marcados con path=."),
            )
        if interpretation.kind == "refactor_global":
            return (
                PipelineSubtask("inspect_targets", "Leer archivos afectados y puntos de entrada relevantes."),
                PipelineSubtask("expand_dependencies", "Ampliar contexto con dependencias y tests transversales."),
                PipelineSubtask("prepare_patch", "Preparar refactor en bloques SEARCH/REPLACE aplicables con path=."),
                PipelineSubtask("validate_output", "Dejar riesgos y validacion esperada claros antes de aplicar."),
            )
        if interpretation.kind == "review":
            return (
                PipelineSubtask("inspect_targets", "Leer la evidencia principal del repo."),
                PipelineSubtask("expand_dependencies", "Cruzar dependencias y tests relevantes."),
                PipelineSubtask("report_findings", "Preparar hallazgos, riesgos y pruebas faltantes."),
            )
        return (
            PipelineSubtask("inspect_targets", "Recuperar el contexto minimo necesario."),
            PipelineSubtask("report_findings", "Responder con evidencia concreta del repo."),
        )

    def requires_plan_approval(
        self,
        interpretation: PipelineInterpretation,
        plan: PipelinePlan,
        *,
        approved_plan: PendingPlan | None,
    ) -> bool:
        if approved_plan is not None:
            return False
        if interpretation.kind == "refactor_global":
            return True
        if interpretation.kind != "generate_module":
            return False
        lowered = interpretation.effective_query.lower()
        multi_file_hint = any(
            token in lowered for token in ("tests", "test", "interfaz", "multiples", "múltiples", "varios archivos")
        )
        return len(interpretation.output_paths) >= 2 or multi_file_hint

    @staticmethod
    def generate_plan_summary(interpretation: PipelineInterpretation, plan: PipelinePlan) -> str:
        targets = ", ".join(interpretation.output_paths) or "las rutas de salida necesarias"
        steps = [
            f"1. Confirmar el alcance de `{interpretation.kind}` y las rutas objetivo: {targets}.",
            "2. Revisar convenciones locales y dependencias cercanas antes de proponer archivos nuevos.",
            "3. Preparar los cambios con bloques `path=` (SEARCH/REPLACE en archivos existentes, "
            "archivo completo en los nuevos) para que el patcher pueda aplicarlos.",
        ]
        if plan.should_validate:
            steps.append("4. Incluir o ajustar pruebas relacionadas y dejar la salida lista para validacion.")
        if plan.needs_deep_analysis:
            steps.append("5. Usar analisis estructural automatico como contexto adicional antes de generar codigo.")
        return "\n".join(steps[:5])

    @staticmethod
    def resolve_subtasks(
        subtasks: tuple[PipelineSubtask, ...],
        *,
        interpretation: PipelineInterpretation,
        all_files: tuple[GatheredFile, ...],
        executed_read_targets: tuple[str, ...],
    ) -> tuple[PipelineSubtask, ...]:
        resolved: list[PipelineSubtask] = []
        read_paths = {item.path for item in all_files}
        expanded_paths = set(executed_read_targets)
        for subtask in subtasks:
            status = "pending"
            detail = ""
            if subtask.key == "inspect_targets":
                status = "completed" if read_paths else "pending"
                detail = ", ".join(sorted(read_paths)[:4]) or "Sin lecturas directas."
            elif subtask.key in {"infer_conventions", "expand_dependencies"}:
                status = "completed" if expanded_paths else ("in_progress" if read_paths else "pending")
                detail = ", ".join(sorted(expanded_paths)[:4]) or "Sin expansion adicional."
            elif subtask.key in {"prepare_patch", "report_findings", "validate_output"}:
                status = "ready" if read_paths else "pending"
                detail = PlanEngine._subtask_ready_detail(interpretation)
            resolved.append(
                PipelineSubtask(
                    key=subtask.key,
                    objective=subtask.objective,
                    status=status,
                    detail=detail,
                )
            )
        return tuple(resolved)

    @staticmethod
    def _subtask_ready_detail(interpretation: PipelineInterpretation) -> str:
        if interpretation.kind == "generate_module":
            return "La salida debe incluir archivo(s) completo(s) con path=."
        if interpretation.kind == "debug_fix":
            return "La salida debe cerrar diagnostico, causa raiz y fix aplicable."
        if interpretation.kind == "review":
            return "La salida debe priorizar hallazgos, riesgos y pruebas faltantes."
        return "La salida debe apoyarse en evidencia concreta del repo."

    def response_contract(
        self,
        interpretation: PipelineInterpretation,
        route: RouteDecision,
        effective_mode: str,
    ) -> str:
        suffix = ""
        if getattr(route.reasoning_effort, "value", "") == "xhigh":
            suffix = (
                " En xhigh incluye mapa del problema, hipotesis, contraste de contratos/tests, "
                "revision adversarial y checklist final de cumplimiento."
            )
        if interpretation.kind == "generate_module":
            output_hint = ", ".join(interpretation.output_paths) or "la ruta de salida correcta del nuevo modulo"
            return (
                "Responde preferentemente con un bloque ```json``` estructurado con diagnosis, root_cause, evidence, changes y verification_steps. "
                "Si no puedes, usa este formato legacy: "
                "1) objetivo, 2) notas de integracion, "
                f"3) bloque(s) de codigo completos marcados con `path=` para {output_hint}. "
                "Si generas un archivo nuevo, entrega el contenido completo final."
            ) + suffix
        if interpretation.kind == "debug_fix":
            target_hint = ", ".join(interpretation.target_paths) or "archivo afectado"
            return (
                "Responde con: diagnostico, archivo y linea afectados, causa raiz, verificacion y el fix como "
                f"bloques SEARCH/REPLACE marcados con `path=` para corregir {target_hint}. "
                f"{SURGICAL_FORMAT_HINT} "
                "Alternativa: un bloque ```json``` estructurado con diagnosis, root_cause, evidence, changes y "
                "verification_steps. No entregues solo snippets si propones un fix aplicable."
            ) + suffix
        if interpretation.kind in {"code_edit", "refactor_global"}:
            return (
                "Si propones cambios de codigo, entrega bloques SEARCH/REPLACE marcados con `path=` para cada "
                f"archivo afectado. {SURGICAL_FORMAT_HINT} "
                "Alternativa: un bloque ```json``` estructurado con `changes`."
            ) + suffix
        if effective_mode == "revision":
            return (
                "Responde como revision tecnica. Prefiere un bloque ```json``` estructurado con `findings`, `evidence`, "
                "`tests_or_validation` y `conclusion`. Como fallback, entrega hallazgos, evidencia, riesgos y pruebas faltantes."
            ) + suffix
        return f"Responde apoyandote en la ruta de trabajo `{route.reason}` y en la evidencia recuperada." + suffix

    def record_plan_approval(self, interpretation: PipelineInterpretation) -> None:
        kind = interpretation.kind or "unknown"
        self._plan_approval_counts[kind] = self._plan_approval_counts.get(kind, 0) + 1
        self.activity_logger.info(
            f"Plan approval requerido para {kind} (contador de sesion: {self._plan_approval_counts[kind]})."
        )

    @property
    def approval_counts(self) -> dict[str, int]:
        return dict(self._plan_approval_counts)
