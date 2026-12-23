from __future__ import annotations

import re
from dataclasses import dataclass

from nexo.contracts import ActionResult, AgentAction, AgentGoal, ReasoningEffort

READ_ACTIONS = {"resolve_target", "read_file", "read_dependencies", "read_related_tests", "search_code"}


@dataclass(frozen=True)
class PlannerSignals:
    interpretation: object | None = None
    route: object | None = None
    learning_profile: object | None = None
    strategy: object | None = None
    retrieval: object | None = None
    active_mode: str = "programacion"
    expected_actions: tuple[str, ...] = ()


class AgentPlanner:
    def build_goal(
        self,
        raw_user_input: str,
        *,
        interpretation: object | None = None,
        route: object | None = None,
        learning_profile: object | None = None,
        strategy: object | None = None,
        retrieval: object | None = None,
        active_mode: str = "programacion",
    ) -> AgentGoal:
        signals = PlannerSignals(
            interpretation=interpretation,
            route=route,
            learning_profile=learning_profile,
            strategy=strategy,
            retrieval=retrieval,
            active_mode=active_mode,
        )
        kind = str(getattr(interpretation, "kind", "") or getattr(route, "reason", "") or active_mode or "general")
        normalized = str(getattr(interpretation, "effective_query", "") or raw_user_input).strip()
        return AgentGoal(
            raw_user_input=raw_user_input,
            normalized_goal=normalized,
            kind=kind,
            success_criteria=self._success_criteria(kind, interpretation),
            constraints=self._constraints(signals),
            risk_level=self._risk_level(kind, interpretation, strategy, learning_profile),
        )

    def create_plan(
        self,
        goal: AgentGoal,
        *,
        interpretation: object | None = None,
        route: object | None = None,
        learning_profile: object | None = None,
        strategy: object | None = None,
        retrieval: object | None = None,
        active_mode: str = "programacion",
        expected_actions: tuple[str, ...] = (),
    ) -> tuple[AgentAction, ...]:
        signals = PlannerSignals(
            interpretation=interpretation,
            route=route,
            learning_profile=learning_profile,
            strategy=strategy,
            retrieval=retrieval,
            active_mode=active_mode,
            expected_actions=expected_actions,
        )
        filesystem_plan = self._filesystem_plan(goal, signals)
        if filesystem_plan:
            return filesystem_plan
        kind = goal.kind
        if self._is_deep_investigation(signals):
            return self._deep_investigation_plan(goal, signals)
        if kind in {"debug_fix", "fix_request", "stack_trace_o_error", "code_edit"}:
            return self._debug_fix_plan(goal, signals)
        if kind == "generate_module":
            return self._generate_module_plan(goal, signals)
        if kind in {"review", "revision"}:
            return self._review_plan(goal, signals)
        return self._general_plan(goal, signals)

    def revise_plan(
        self,
        goal: AgentGoal,
        state,
        *,
        failed_result: ActionResult | None = None,
    ) -> tuple[AgentAction, ...]:
        if failed_result and failed_result.status == "blocked":
            return ()
        if failed_result and "No existe" in failed_result.error:
            return (
                AgentAction(
                    name="search_code",
                    args={"query": goal.normalized_goal},
                    reason="La accion anterior no encontro contexto suficiente.",
                    expected_output="rutas candidatas para reintentar",
                    risk_level="low",
                ),
                AgentAction(
                    name="evaluate_progress",
                    args={},
                    reason="Reevaluar objetivo tras recuperar mas evidencia.",
                    expected_output="estado de avance",
                    risk_level="low",
                ),
            )
        return (
            AgentAction(
                name="evaluate_progress",
                args={},
                reason="Revisar si el plan requiere mas acciones.",
                expected_output="decision de continuar o detener",
                risk_level="low",
            ),
        )

    def _deep_investigation_plan(self, goal: AgentGoal, signals: PlannerSignals) -> tuple[AgentAction, ...]:
        paths = self._candidate_paths(signals)
        primary_path = paths[0] if paths else ""
        actions: list[AgentAction] = [
            AgentAction(
                name="inspect_inventory",
                args={},
                reason="Mapear la superficie del repo antes de profundizar.",
                expected_output="inventario operativo del proyecto",
                risk_level="low",
            ),
            AgentAction(
                name="resolve_target",
                args={"query": goal.normalized_goal},
                reason="Confirmar archivos candidatos para la investigacion profunda.",
                expected_output="rutas candidatas ordenadas",
                risk_level="low",
            ),
            AgentAction(
                name="inspect_recent_failures",
                args={"limit": 6},
                reason="Cruzar el objetivo con fallos historicos verificables.",
                expected_output="fallos operativos recientes",
                risk_level="low",
            ),
        ]
        if primary_path:
            actions.append(
                AgentAction(
                    name="read_file",
                    args={"path": primary_path},
                    reason="Leer primero el archivo objetivo mas probable.",
                    expected_output="contenido del archivo principal",
                    risk_level="low",
                )
            )
        else:
            actions.append(
                AgentAction(
                    name="search_code",
                    args={"query": goal.normalized_goal},
                    reason="No hay ruta primaria clara; ampliar evidencia sin modificar nada.",
                    expected_output="contexto relevante del repo",
                    risk_level="low",
                )
            )
        if goal.kind in {"debug_fix", "fix_request", "stack_trace_o_error", "code_edit", "refactor_global"}:
            actions.append(
                AgentAction(
                    name="read_related_tests",
                    args={"path": primary_path},
                    reason="Mapear tests o validacion cercana antes de cerrar la investigacion.",
                    expected_output="tests relacionados",
                    risk_level="low",
                )
            )
        else:
            actions.append(
                AgentAction(
                    name="consult_operational_memory",
                    args={},
                    reason="Recuperar preferencias o sesgos operativos del runtime.",
                    expected_output="preferencias operativas persistidas",
                    risk_level="low",
                )
            )
        actions.append(
            AgentAction(
                name="stop",
                args={},
                reason="Cerrar el prepass tras reunir evidencia segura y suficiente.",
                expected_output="prepass completado",
                risk_level="low",
            )
        )
        return tuple(actions)

    def _debug_fix_plan(self, goal: AgentGoal, signals: PlannerSignals) -> tuple[AgentAction, ...]:
        paths = self._candidate_paths(signals)
        actions: list[AgentAction] = [
            AgentAction(
                name="resolve_target",
                args={"query": goal.normalized_goal},
                reason="Localizar archivos probablemente afectados.",
                expected_output="rutas candidatas",
                risk_level="low",
            )
        ]
        for path in paths[:2]:
            actions.append(
                AgentAction(
                    name="read_file",
                    args={"path": path},
                    reason="Leer el archivo objetivo antes de razonar sobre el fix.",
                    expected_output="contenido relevante del archivo",
                    risk_level="low",
                )
            )
        if getattr(signals.strategy, "expand_dependencies_immediately", False) and paths:
            actions.append(
                AgentAction(
                    name="read_dependencies",
                    args={"path": paths[0]},
                    reason="Inspeccionar dependencias locales del archivo afectado.",
                    expected_output="dependencias relacionadas",
                    risk_level="low",
                )
            )
        if getattr(signals.strategy, "load_related_tests", False) or self._looks_like_fix(goal.normalized_goal):
            actions.append(
                AgentAction(
                    name="read_related_tests",
                    args={"path": paths[0] if paths else ""},
                    reason="Buscar validacion existente relacionada con el cambio.",
                    expected_output="tests candidatos",
                    risk_level="low",
                )
            )
        actions.extend(
            [
                AgentAction(
                    name="analyze_failure",
                    args={"query": goal.normalized_goal},
                    reason="Construir hipotesis de causa raiz con evidencia local.",
                    expected_output="diagnostico y causa probable",
                    risk_level="low",
                ),
                AgentAction(
                    name="propose_patch",
                    args={"target": paths[0] if paths else ""},
                    reason="Preparar patch preview sin escribir a disco.",
                    expected_output="PendingPatch o explicacion de bloqueo",
                    risk_level="medium",
                ),
                AgentAction(
                    name="validate_patch",
                    args={},
                    reason="Validar que el patch propuesto sea coherente antes de solicitar aplicacion.",
                    expected_output="resultado de validacion",
                    risk_level="low",
                ),
            ]
        )
        return tuple(actions)

    def _generate_module_plan(self, goal: AgentGoal, signals: PlannerSignals) -> tuple[AgentAction, ...]:
        output_paths = tuple(str(item) for item in getattr(signals.interpretation, "output_paths", ()) or ())
        reference_paths = tuple(str(item) for item in getattr(signals.interpretation, "reference_paths", ()) or ())
        return (
            AgentAction(
                name="inspect_project_structure",
                args={},
                reason="Entender estructura antes de generar archivos.",
                expected_output="resumen de estructura del proyecto",
                risk_level="low",
            ),
            AgentAction(
                name="read_reference_files",
                args={"paths": list(reference_paths)},
                reason="Leer patrones existentes para mantener convenciones.",
                expected_output="referencias de estilo y contratos",
                risk_level="low",
            ),
            AgentAction(
                name="infer_conventions",
                args={},
                reason="Inferir convenciones antes de preparar el archivo.",
                expected_output="convenciones aplicables",
                risk_level="low",
            ),
            AgentAction(
                name="generate_file",
                args={"path": output_paths[0] if output_paths else ""},
                reason="Preparar archivo generado como PendingPatch, sin escribirlo.",
                expected_output="PendingPatch preview",
                risk_level="medium",
            ),
            AgentAction(
                name="validate_generated_code",
                args={},
                reason="Validar estructura del codigo generado.",
                expected_output="resultado de validacion",
                risk_level="low",
            ),
        )

    def _review_plan(self, goal: AgentGoal, signals: PlannerSignals) -> tuple[AgentAction, ...]:
        paths = self._candidate_paths(signals)
        return (
            AgentAction(
                name="select_relevant_files",
                args={"query": goal.normalized_goal},
                reason="Seleccionar evidencia concreta para la revision.",
                expected_output="archivos relevantes",
                risk_level="low",
            ),
            AgentAction(
                name="read_file",
                args={"path": paths[0] if paths else ""},
                reason="Leer el archivo principal de la revision.",
                expected_output="contenido relevante",
                risk_level="low",
            ),
            AgentAction(
                name="analyze_risks",
                args={},
                reason="Identificar riesgos y regresiones.",
                expected_output="hallazgos priorizados",
                risk_level="low",
            ),
            AgentAction(
                name="suggest_tests",
                args={},
                reason="Sugerir pruebas faltantes o validacion.",
                expected_output="tests recomendados",
                risk_level="low",
            ),
        )

    def _general_plan(self, goal: AgentGoal, signals: PlannerSignals) -> tuple[AgentAction, ...]:
        return (
            AgentAction(
                name="search_code",
                args={"query": goal.normalized_goal},
                reason="Recuperar evidencia local antes de responder.",
                expected_output="contexto relevante",
                risk_level="low",
            ),
            AgentAction(
                name="evaluate_progress",
                args={},
                reason="Determinar si hay evidencia suficiente para cerrar.",
                expected_output="estado del objetivo",
                risk_level="low",
            ),
        )

    @classmethod
    def _filesystem_plan(cls, goal: AgentGoal, signals: PlannerSignals) -> tuple[AgentAction, ...]:
        expected = set(signals.expected_actions)
        public_actions = expected.intersection({"list_roots", "search_files", "read_file", "list_dir"})
        if not public_actions:
            return ()
        paths = cls._candidate_paths(signals)
        actions: list[AgentAction] = []
        if "list_roots" in public_actions:
            actions.append(
                AgentAction(
                    name="list_roots",
                    args={},
                    reason="Enumerar las ubicaciones reales disponibles sin asumir un proyecto.",
                    expected_output="discos y volumenes disponibles",
                    risk_level="low",
                )
            )
        if "list_dir" in public_actions:
            actions.append(
                AgentAction(
                    name="list_dir",
                    args={"path": paths[0] if paths else ""},
                    reason="Listar la carpeta solicitada mediante el alcance de la conversacion.",
                    expected_output="entradas de la carpeta",
                    risk_level="low",
                )
            )
        if "read_file" in public_actions and paths:
            actions.append(
                AgentAction(
                    name="read_file",
                    args={"path": paths[0]},
                    reason="Leer la ruta solicitada sin cambiar implicitamente el proyecto.",
                    expected_output="contenido o metadatos extraidos",
                    risk_level="low",
                )
            )
        if "search_files" in public_actions:
            query = cls._global_search_query(goal.normalized_goal, paths)
            actions.append(
                AgentAction(
                    name="search_files",
                    args={"query": query, "mode": "auto"},
                    reason="Buscar en el sistema de archivos real, no solo en el indice del proyecto.",
                    expected_output="resultados progresivos y cursor reanudable",
                    risk_level="low",
                )
            )
        return tuple(actions)

    @staticmethod
    def _global_search_query(goal_text: str, paths: tuple[str, ...]) -> str:
        if paths:
            return paths[0].replace("\\", "/").rsplit("/", 1)[-1]
        stripped = goal_text.strip()
        stripped = re.sub(
            r"^\s*(?:busca(?:me)?|buscar|encuentra|localiza)\s+(?:(?:el|la|los|las|mis?)\s+)?"
            r"(?:(?:archivo|archivos|fichero|ficheros)\s+)?",
            "",
            stripped,
            flags=re.IGNORECASE,
        ).strip(" \t\r\n?.!")
        return stripped or "*"

    @staticmethod
    def _candidate_paths(signals: PlannerSignals) -> tuple[str, ...]:
        ordered: list[str] = []
        interpretation = signals.interpretation
        for group_name in ("target_paths", "reference_paths", "output_paths"):
            for path in getattr(interpretation, group_name, ()) or ():
                if path and path not in ordered:
                    ordered.append(str(path))
        for path in getattr(signals.strategy, "risk_paths", ()) or ():
            if path and path not in ordered:
                ordered.append(str(path))
        for path in getattr(signals.retrieval, "selected_paths", ()) or ():
            if path and path not in ordered:
                ordered.append(str(path))
        return tuple(ordered)

    @staticmethod
    def _constraints(signals: PlannerSignals) -> tuple[str, ...]:
        constraints = [
            "local-first",
            "no aplicar patches automaticamente",
            "respetar las carpetas activas y clasificar rutas externas por su destino canonico",
            "delegar aprobaciones y bypass automatico en PermissionModePolicy",
        ]
        if getattr(signals.route, "prefer_cloud_fallback", False):
            constraints.append("cloud fallback solo si esta configurado")
        return tuple(constraints)

    @staticmethod
    def _success_criteria(kind: str, interpretation: object | None) -> tuple[str, ...]:
        if kind in {"debug_fix", "fix_request", "stack_trace_o_error", "code_edit"}:
            return (
                "identificar archivo afectado",
                "explicar causa raiz con evidencia",
                "proponer patch aplicable sin afirmar que se aplico",
                "validar imports o sintaxis cuando sea viable",
            )
        if kind == "generate_module":
            return (
                "generar archivo completo",
                "respetar convenciones locales",
                "incluir ruta objetivo",
                "sugerir integracion o pruebas",
            )
        if kind in {"review", "revision"}:
            return (
                "identificar hallazgos con evidencia",
                "citar rutas o archivos relevantes",
                "priorizar riesgos",
                "mencionar pruebas faltantes",
            )
        if getattr(interpretation, "expects_patch", False):
            return ("proponer cambios verificables", "no aplicar cambios automaticamente")
        return ("responder con evidencia local suficiente",)

    @staticmethod
    def _risk_level(kind: str, interpretation: object | None, strategy: object | None, profile: object | None) -> str:
        if kind in {"debug_fix", "code_edit", "generate_module"} or getattr(interpretation, "expects_patch", False):
            return "medium"
        if getattr(strategy, "risk_paths", ()):
            return "medium"
        if getattr(profile, "module_risk_scores", None):
            return "low"
        return "low"

    @staticmethod
    def _looks_like_fix(text: str) -> bool:
        lowered = text.lower()
        return any(marker in lowered for marker in ("error", "traceback", "bug", "fix", "corrige", "fallo"))

    @staticmethod
    def _is_deep_investigation(signals: PlannerSignals) -> bool:
        route = signals.route
        return getattr(route, "reasoning_effort", ReasoningEffort.MEDIUM) == ReasoningEffort.XHIGH
