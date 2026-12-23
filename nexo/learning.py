from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager


@dataclass(frozen=True)
class LearningProfile:
    cloud_threshold_override: int | None
    prefer_dependencies_early: bool
    prefer_compact_responses: bool
    prefer_applicable_diffs: bool
    dominant_task_type: str
    module_risk_scores: dict[str, float]
    raw_pattern_lines: tuple[str, ...]
    regression_flags: tuple[tuple[str, int], ...] = ()
    prefer_cloud_for_tasks: bool = False
    intent_weight_overrides: tuple[tuple[str, tuple[tuple[str, float], ...]], ...] = ()
    operational_recommendations: tuple[str, ...] = ()

    @classmethod
    def empty(cls) -> LearningProfile:
        return cls(
            cloud_threshold_override=None,
            prefer_dependencies_early=False,
            prefer_compact_responses=False,
            prefer_applicable_diffs=False,
            dominant_task_type="general",
            module_risk_scores={},
            raw_pattern_lines=(),
            regression_flags=(),
            prefer_cloud_for_tasks=False,
            intent_weight_overrides=(),
            operational_recommendations=(),
        )

    @property
    def regression_flag_map(self) -> dict[str, int]:
        return dict(self.regression_flags)

    @property
    def intent_weight_override_map(self) -> dict[str, dict[str, float]]:
        return {intent: dict(weights) for intent, weights in self.intent_weight_overrides}


class LearningEngine:
    def __init__(
        self,
        *,
        project_context: ProjectContextManager,
        inventory: ProjectInventory,
    ) -> None:
        self.project_context = project_context
        self.inventory = inventory
        self._convention_cache: list[str] | None = None
        self._convention_cache_signature: tuple[tuple[str, int], ...] = ()

    def invalidate(self) -> None:
        self._convention_cache = None
        self._convention_cache_signature = ()

    def build_profile(
        self,
        reflection_rows: list[dict],
        memory_rows: list[dict],
        workflow_rows: list[dict],
        meta_reflection: dict[str, object] | None = None,
    ) -> LearningProfile:
        reflection_lines = self._reflection_pattern_lines(reflection_rows)
        convention_lines = self.project_convention_lines()
        error_lines = self._frequent_error_lines(memory_rows)
        preference_lines, prefer_compact, prefer_diffs = self._user_preference_lines(memory_rows)
        dominant_task_type = self._dominant_task_type(reflection_rows, memory_rows, workflow_rows)
        normalized_meta = self._normalize_meta_reflection(meta_reflection)
        module_risk_scores = self._module_risk_scores(workflow_rows)
        regression_flags = self._module_regression_flags(workflow_rows)
        intent_weight_overrides = self._intent_weight_overrides(module_risk_scores)
        module_risk_scores = self._merge_meta_risk_scores(module_risk_scores, normalized_meta)
        intent_weight_overrides = self._merge_meta_weight_overrides(intent_weight_overrides, normalized_meta)
        prefer_dependencies_early = self._prefer_dependencies_early(reflection_rows, workflow_rows, dominant_task_type)
        cloud_threshold_override = self._cloud_threshold_override(workflow_rows, dominant_task_type)
        prefer_cloud_for_tasks = self._prefer_cloud_for_tasks(workflow_rows, dominant_task_type)
        meta_summary = (normalized_meta or {}).get("summary_lines", [])
        meta_summary_list = meta_summary if isinstance(meta_summary, list) else []
        meta_lines = tuple(str(item) for item in meta_summary_list if str(item).strip())
        meta_recommended = (normalized_meta or {}).get("recommended_actions", [])
        meta_recommended_list = meta_recommended if isinstance(meta_recommended, list) else []
        operational_recommendations = tuple(
            dict.fromkeys(str(item).strip() for item in meta_recommended_list if str(item).strip())
        )[:5]
        raw_pattern_lines = tuple(
            dict.fromkeys(
                [
                    *reflection_lines,
                    *convention_lines,
                    *error_lines,
                    *preference_lines,
                    *meta_lines,
                    *self._strategy_hint_lines(
                        prefer_dependencies_early=prefer_dependencies_early,
                        prefer_cloud_for_tasks=prefer_cloud_for_tasks,
                        dominant_task_type=dominant_task_type,
                        module_risk_scores=module_risk_scores,
                        regression_flags=regression_flags,
                    ),
                ]
            )
        )
        return LearningProfile(
            cloud_threshold_override=cloud_threshold_override,
            prefer_dependencies_early=prefer_dependencies_early,
            prefer_compact_responses=prefer_compact,
            prefer_applicable_diffs=prefer_diffs,
            dominant_task_type=dominant_task_type,
            module_risk_scores=module_risk_scores,
            raw_pattern_lines=raw_pattern_lines,
            regression_flags=regression_flags,
            prefer_cloud_for_tasks=prefer_cloud_for_tasks,
            intent_weight_overrides=intent_weight_overrides,
            operational_recommendations=operational_recommendations,
        )

    @staticmethod
    def _normalize_meta_reflection(
        meta_reflection: dict[str, object] | None,
    ) -> dict[str, object] | None:
        """Lleva la reflexion meta a una forma canonica que los merges entienden.

        Acepta dos esquemas y los reconcilia:

        - El real serializado por ``MetaReflection.to_dict`` (claves
          ``module_risk_adjustments``, ``pattern_lines`` e ``intent_weight_overrides``
          como lista de dicts ``{intent, weights:[{category, weight}]}``).
        - El esquema legacy/directo (``module_risk_scores`` como dict, ``summary_lines``
          e ``intent_weight_overrides`` como pares anidados).

        Antes de esta normalizacion los merges leian claves (``module_risk_scores`` /
        ``summary_lines`` / pares anidados) que el serializador real nunca producia, de
        modo que las senales estructuradas del ciclo de sueno (riesgo por modulo, pesos
        por intent y recomendaciones) no llegaban al ``LearningProfile`` en produccion.
        Soportar ambos esquemas cierra el lazo real sin romper pruebas existentes.
        """
        if not meta_reflection:
            return None

        def _as_iterable(value: object) -> tuple[object, ...]:
            # El dict proviene de JSON: cualquier campo puede venir con un tipo
            # inesperado. Solo iteramos listas/tuplas reales; el resto se ignora.
            if isinstance(value, (list, tuple)):
                return tuple(value)
            return ()

        def _as_float(value: object) -> float | None:
            if isinstance(value, (int, float)):
                return float(value)
            if isinstance(value, str):
                try:
                    return float(value)
                except ValueError:
                    return None
            return None

        risk_scores: dict[str, float] = {}
        raw_scores = meta_reflection.get("module_risk_scores", {})
        if isinstance(raw_scores, dict):
            for path, value in raw_scores.items():
                score = _as_float(value)
                if score is not None:
                    risk_scores[str(path)] = max(score, risk_scores.get(str(path), 0.0))
        for item in _as_iterable(meta_reflection.get("module_risk_adjustments", [])):
            path = ""
            score_val: float | None = None
            if isinstance(item, dict):
                path = str(item.get("path", "")).strip()
                score_val = _as_float(item.get("score", 0.0))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                path = str(item[0]).strip()
                score_val = _as_float(item[1])
            if path and score_val is not None:
                risk_scores[path] = max(score_val, risk_scores.get(path, 0.0))

        intent_overrides: list[tuple[str, tuple[tuple[str, float], ...]]] = []
        for item in _as_iterable(meta_reflection.get("intent_weight_overrides", [])):
            intent = ""
            weights: list[tuple[str, float]] = []
            if isinstance(item, dict):
                intent = str(item.get("intent", "")).strip()
                for weight in _as_iterable(item.get("weights", [])):
                    if not isinstance(weight, dict):
                        continue
                    category = str(weight.get("category", "")).strip()
                    value = _as_float(weight.get("weight", 0.0))
                    if category and value is not None:
                        weights.append((category, value))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                intent = str(item[0]).strip()
                for pair in _as_iterable(item[1]):
                    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                        continue
                    category = str(pair[0]).strip()
                    value = _as_float(pair[1])
                    if category and value is not None:
                        weights.append((category, value))
            if intent and weights:
                intent_overrides.append((intent, tuple(weights)))

        summary_raw = meta_reflection.get("summary_lines") or meta_reflection.get("pattern_lines", [])
        summary_lines = [str(item) for item in _as_iterable(summary_raw) if str(item).strip()]
        recommended = [
            str(item) for item in _as_iterable(meta_reflection.get("recommended_actions", [])) if str(item).strip()
        ]

        return {
            "module_risk_scores": risk_scores,
            "intent_weight_overrides": intent_overrides,
            "summary_lines": summary_lines,
            "recommended_actions": recommended,
            "generated_at": str(meta_reflection.get("generated_at", "")),
        }

    @staticmethod
    def _merge_meta_risk_scores(
        base_scores: dict[str, float],
        meta_reflection: dict[str, object] | None,
    ) -> dict[str, float]:
        if not meta_reflection:
            return base_scores
        merged = dict(base_scores)
        for path, value in (meta_reflection.get("module_risk_scores", {}) or {}).items():
            try:
                merged[str(path)] = max(float(value), merged.get(str(path), 0.0))
            except (TypeError, ValueError):
                continue
        return merged

    @staticmethod
    def _merge_meta_weight_overrides(
        base_overrides: tuple[tuple[str, tuple[tuple[str, float], ...]], ...],
        meta_reflection: dict[str, object] | None,
    ) -> tuple[tuple[str, tuple[tuple[str, float], ...]], ...]:
        if not meta_reflection:
            return base_overrides
        merged: dict[str, dict[str, float]] = {intent: dict(weights) for intent, weights in base_overrides}
        for raw_item in meta_reflection.get("intent_weight_overrides", []) or []:
            if not isinstance(raw_item, (list, tuple)) or len(raw_item) != 2:
                continue
            intent = str(raw_item[0]).strip()
            raw_weights = raw_item[1]
            if not intent or not isinstance(raw_weights, (list, tuple)):
                continue
            bucket = merged.setdefault(intent, {})
            for pair in raw_weights:
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    continue
                category = str(pair[0]).strip()
                try:
                    weight = float(pair[1])
                except (TypeError, ValueError):
                    continue
                if category:
                    bucket[category] = max(weight, bucket.get(category, 0.0))
        return tuple((intent, tuple(weights.items())) for intent, weights in merged.items())

    def render_learning_context(self, profile: LearningProfile) -> str:
        if not profile.raw_pattern_lines and not profile.regression_flags and not profile.operational_recommendations:
            return ""
        lines = ["Aprendizajes persistentes del proyecto:"]
        lines.extend(f"- {item}" for item in profile.raw_pattern_lines[:12])
        for path, count in profile.regression_flags[:4]:
            if count > 0:
                lines.append(
                    f"- Advertencia de regresion: {path} acumula {count} ciclo(s) repair->fail; cambiarlo con cautela."
                )
        if profile.operational_recommendations:
            lines.append(
                "Recomendaciones operativas del ultimo ciclo Auto-Dream (derivadas de fallos recurrentes por modulo):"
            )
            lines.extend(f"- {item}" for item in profile.operational_recommendations[:5])
        return "\n".join(lines)[:1600]

    def project_convention_lines(self) -> list[str]:
        python_entries = [entry for entry in self.inventory.snapshot.files if entry.path.endswith(".py")]
        current_signature = tuple((entry.path, entry.mtime) for entry in python_entries)
        if self._convention_cache is not None and self._convention_cache_signature == current_signature:
            return list(self._convention_cache)
        if not python_entries:
            self._convention_cache = []
            self._convention_cache_signature = current_signature
            return []

        package_roots = {
            entry.path.split("/", 1)[0]
            for entry in python_entries
            if "/" in entry.path and not entry.path.startswith("tests/")
        }
        absolute_imports = 0
        relative_imports = 0
        snake_case_files = 0
        test_style = 0

        for entry in python_entries[:14]:
            try:
                _, content = self.project_context.read_text_file(entry.path, max_chars=2400)
            except (OSError, ValueError):
                continue
            relative_imports += len(re.findall(r"^\s*from\s+\.+", content, flags=re.MULTILINE))
            for root in package_roots:
                absolute_imports += len(
                    re.findall(
                        rf"^\s*(?:from\s+{re.escape(root)}(?:\.|\s)|import\s+{re.escape(root)}(?:\.|\s|$))",
                        content,
                        flags=re.MULTILINE,
                    )
                )
            if re.fullmatch(r"[a-z0-9_]+", Path(entry.path).stem):
                snake_case_files += 1
            if entry.path.startswith("tests/") and Path(entry.path).name.startswith("test_"):
                test_style += 1

        lines: list[str] = []
        if absolute_imports >= max(1, relative_imports + 1):
            lines.append("Convencion detectada: este proyecto favorece imports absolutos.")
        elif relative_imports >= max(1, absolute_imports + 1):
            lines.append("Convencion detectada: este proyecto usa imports relativos locales.")
        if snake_case_files >= max(2, len(python_entries[:14]) // 2):
            lines.append("Convencion detectada: los modulos Python siguen naming snake_case.")
        if test_style >= 1:
            lines.append("Convencion detectada: los tests usan el patron `tests/test_*.py`.")
        self._convention_cache = list(lines)
        self._convention_cache_signature = current_signature
        return list(lines)

    @staticmethod
    def _reflection_pattern_lines(rows: list[dict]) -> list[str]:
        if not rows:
            return []
        optimizations = Counter(str(row.get("optimization", "")).strip() for row in rows if row.get("optimization"))
        ignored = Counter(str(row.get("ignored_signal", "")).strip() for row in rows if row.get("ignored_signal"))
        assumptions = Counter(str(row.get("assumption", "")).strip() for row in rows if row.get("assumption"))
        route_reasons = Counter(str(row.get("route_reason", "")).strip() for row in rows if row.get("route_reason"))

        lines: list[str] = []
        for text, total in optimizations.most_common(2):
            if total >= 2:
                lines.append(f"Patron recurrente ({total}x): {text}")
        for text, total in ignored.most_common(2):
            if total >= 2:
                lines.append(f"Senal ignorada frecuente ({total}x): {text}")
        for text, total in assumptions.most_common(2):
            if total >= 2:
                lines.append(f"Supuesto estable ({total}x): {text}")
        if route_reasons:
            common_route, total = route_reasons.most_common(1)[0]
            if common_route and total >= 2:
                lines.append(f"Tipo de tarea dominante reciente: {common_route}")
        return lines

    @staticmethod
    def _frequent_error_lines(rows: list[dict]) -> list[str]:
        counter: Counter[str] = Counter()
        for row in rows:
            user_text = str(row.get("user", ""))
            for match in re.findall(
                r"[A-Za-z]+Error|traceback|exception|module not found", user_text, flags=re.IGNORECASE
            ):
                counter[match.lower()] += 1
        lines: list[str] = []
        for error_name, total in counter.most_common(3):
            if total >= 2:
                lines.append(f"Error recurrente detectado: {error_name} ({total} apariciones recientes).")
        return lines

    @staticmethod
    def _user_preference_lines(rows: list[dict]) -> tuple[list[str], bool, bool]:
        prompts = [str(row.get("user", "")).lower() for row in rows if str(row.get("user", "")).strip()]
        lines: list[str] = []
        prefer_compact = sum("conciso" in prompt or "breve" in prompt for prompt in prompts) >= 2
        prefer_diffs = (
            sum(
                "diff" in prompt or "patch" in prompt or "aplica" in prompt or "aplicar" in prompt for prompt in prompts
            )
            >= 2
        )
        if sum("español" in prompt or "espanol" in prompt for prompt in prompts) >= 1:
            lines.append("Preferencia del usuario: respuestas en espanol.")
        if prefer_compact:
            lines.append("Preferencia del usuario: respuestas compactas y directas.")
        if prefer_diffs:
            lines.append("Preferencia del usuario: priorizar cambios aplicables con diff o patch.")
        return lines, prefer_compact, prefer_diffs

    @staticmethod
    def _dominant_task_type(
        reflection_rows: list[dict],
        memory_rows: list[dict],
        workflow_rows: list[dict],
    ) -> str:
        counter: Counter[str] = Counter()
        for row in reflection_rows:
            reason = str(row.get("route_reason", "")).strip()
            if reason:
                counter[reason] += 1
        for row in memory_rows:
            reason = str(row.get("route_reason", "")).strip()
            if reason:
                counter[reason] += 1
        for row in workflow_rows:
            kind = str(row.get("pipeline_kind", "")).strip()
            reason = str(row.get("route_reason", "")).strip()
            if kind:
                counter[kind] += 2
            if reason:
                counter[reason] += 1
        if not counter:
            return "general"
        return counter.most_common(1)[0][0]

    @staticmethod
    def _prefer_dependencies_early(
        reflection_rows: list[dict],
        workflow_rows: list[dict],
        dominant_task_type: str,
    ) -> bool:
        if dominant_task_type in {"debug_fix", "fix_request", "stack_trace_o_error"}:
            return True
        debugish = [
            row
            for row in workflow_rows
            if str(row.get("pipeline_kind", "")) == "debug_fix"
            or str(row.get("route_reason", "")) in {"fix_request", "stack_trace_o_error"}
        ]
        if not debugish:
            return False
        revision_heavy = sum(
            list(row.get("workflow_nodes", [])).count("self_revision") >= 1
            or str(row.get("validation_status", "")).upper() == "REVISE"
            for row in debugish
        )
        if revision_heavy >= max(2, len(debugish) // 2):
            return True
        optimization_hits = sum("dependenc" in str(row.get("optimization", "")).lower() for row in reflection_rows)
        return optimization_hits >= 2

    @staticmethod
    def _cloud_threshold_override(workflow_rows: list[dict], dominant_task_type: str) -> int | None:
        if dominant_task_type in {"analisis_estructural", "consulta_larga"}:
            return 900
        escalation_rows = [
            row
            for row in workflow_rows
            if str(row.get("model_alias", "")) == "cloud_fallback"
            or list(row.get("workflow_nodes", [])).count("self_revision") >= 2
        ]
        if not escalation_rows:
            return None
        prompt_budgets = [int(row.get("prompt_tokens", 0) or 0) for row in escalation_rows]
        if prompt_budgets and max(prompt_budgets) >= 250:
            return 900
        if len(escalation_rows) >= 2:
            return 1000
        if any(str(row.get("model_alias", "")) == "cloud_fallback" for row in escalation_rows):
            return 1000
        return None

    @staticmethod
    def _prefer_cloud_for_tasks(workflow_rows: list[dict], dominant_task_type: str) -> bool:
        if dominant_task_type in {"analisis_estructural", "consulta_larga"}:
            return True
        cloud_rows = [row for row in workflow_rows if str(row.get("model_alias", "")) == "cloud_fallback"]
        if len(cloud_rows) >= 2:
            return True
        return any(
            int(row.get("prompt_tokens", 0) or 0) >= 300
            or list(row.get("workflow_nodes", [])).count("self_revision") >= 2
            for row in cloud_rows
        )

    def _module_risk_scores(self, workflow_rows: list[dict]) -> dict[str, float]:
        scores: dict[str, float] = {}
        inventory_paths = {entry.path for entry in self.inventory.snapshot.files}
        if not workflow_rows or not inventory_paths:
            return {}

        for row in workflow_rows:
            touched: set[str] = set()
            for key in (
                "selected_paths",
                "pipeline_output_paths",
                "pipeline_read_targets",
                "pipeline_executed_read_targets",
            ):
                touched.update(str(item) for item in row.get(key, []) if str(item))
            runtime_state = row.get("runtime_task_state") or {}
            if isinstance(runtime_state, dict):
                touched.update(str(item) for item in runtime_state.get("read_paths", []) if str(item))
                if str(runtime_state.get("status", "")) == "rolled_back":
                    for path in list(touched):
                        scores[path] = scores.get(path, 0.0) + 1.0

            issues = [str(item) for item in row.get("validation_issues", []) if str(item)]
            revision_count = list(row.get("workflow_nodes", [])).count("self_revision")
            base_increment = 0.0
            if issues:
                base_increment += 0.55
            if revision_count:
                base_increment += min(0.6, revision_count * 0.2)
            if str(row.get("validation_status", "")).upper() == "REVISE":
                base_increment += 0.25
            matched_issue_paths = self._issue_matched_paths(issues, inventory_paths)
            touched.update(matched_issue_paths)
            for path in touched:
                if path in inventory_paths:
                    scores[path] = scores.get(path, 0.0) + base_increment

        if not scores:
            return {}
        max_score = max(scores.values()) or 1.0
        return {path: round(min(1.0, value / max_score), 4) for path, value in sorted(scores.items()) if value > 0}

    def _module_regression_flags(self, workflow_rows: list[dict]) -> tuple[tuple[str, int], ...]:
        inventory_paths = {entry.path for entry in self.inventory.snapshot.files}
        if not workflow_rows or not inventory_paths:
            return ()

        regression_counts: Counter[str] = Counter()
        last_clean_session: dict[str, str] = {}
        for index, row in enumerate(workflow_rows):
            touched = self._workflow_touched_paths(row, inventory_paths)
            if not touched:
                continue
            session_key = self._workflow_session_key(row, index)
            if self._workflow_row_has_issues(row):
                for path in touched:
                    previous_clean = last_clean_session.get(path)
                    if previous_clean and previous_clean != session_key:
                        regression_counts[path] += 1
                        del last_clean_session[path]
                continue
            if self._workflow_row_is_clean(row):
                for path in touched:
                    last_clean_session[path] = session_key

        return tuple(
            (path, int(total))
            for path, total in sorted(regression_counts.items(), key=lambda item: (-item[1], item[0]))
            if total > 0
        )

    def _intent_weight_overrides(
        self, module_risk_scores: dict[str, float]
    ) -> tuple[tuple[str, tuple[tuple[str, float], ...]], ...]:
        if not module_risk_scores:
            return ()
        by_path = self.inventory.snapshot.by_path()
        category_scores: dict[str, float] = {}
        for path, score in module_risk_scores.items():
            if score < 0.5:
                continue
            entry = by_path.get(path)
            if not entry:
                continue
            category_scores[entry.category] = max(category_scores.get(entry.category, 0.0), float(score))
        if not category_scores:
            return ()
        weights = tuple(
            (category, round(min(0.22, score * 0.18), 4)) for category, score in sorted(category_scores.items())
        )
        return tuple((intent, weights) for intent in ("debug", "review", "function"))

    def _workflow_touched_paths(self, row: dict, inventory_paths: set[str]) -> set[str]:
        touched: set[str] = set()
        for key in (
            "selected_paths",
            "pipeline_output_paths",
            "pipeline_read_targets",
            "pipeline_executed_read_targets",
        ):
            touched.update(str(item) for item in row.get(key, []) if str(item))
        runtime_state = row.get("runtime_task_state") or {}
        if isinstance(runtime_state, dict):
            touched.update(str(item) for item in runtime_state.get("read_paths", []) if str(item))
        issues = [str(item) for item in row.get("validation_issues", []) if str(item)]
        touched.update(self._issue_matched_paths(issues, inventory_paths))
        return {path for path in touched if path in inventory_paths}

    @staticmethod
    def _workflow_session_key(row: dict, index: int) -> str:
        for key in ("session_id", "session", "project_session", "turn", "timestamp"):
            value = row.get(key)
            if value not in (None, ""):
                return f"{key}:{value}"
        return f"index:{index}"

    @staticmethod
    def _workflow_row_has_issues(row: dict) -> bool:
        issues = [item for item in row.get("validation_issues", []) if str(item)]
        runtime_state = row.get("runtime_task_state") or {}
        runtime_status = str(runtime_state.get("status", "") if isinstance(runtime_state, dict) else "").lower()
        status = str(row.get("validation_status", "")).upper()
        return bool(issues) or status in {"REVISE", "FAIL", "FAILED"} or runtime_status == "rolled_back"

    @classmethod
    def _workflow_row_is_clean(cls, row: dict) -> bool:
        if cls._workflow_row_has_issues(row):
            return False
        status = str(row.get("validation_status", "")).upper()
        return status in {"", "OK", "PASS"} or not row.get("validation_issues")

    @staticmethod
    def _issue_matched_paths(issues: list[str], inventory_paths: set[str]) -> set[str]:
        matched: set[str] = set()
        lowered_inventory = {path.lower(): path for path in inventory_paths}
        for issue in issues:
            lowered_issue = issue.lower()
            for lowered_path, original in lowered_inventory.items():
                name = Path(lowered_path).name
                if lowered_path in lowered_issue or name in lowered_issue:
                    matched.add(original)
        return matched

    @staticmethod
    def _strategy_hint_lines(
        *,
        prefer_dependencies_early: bool,
        prefer_cloud_for_tasks: bool,
        dominant_task_type: str,
        module_risk_scores: dict[str, float],
        regression_flags: tuple[tuple[str, int], ...] = (),
    ) -> list[str]:
        lines: list[str] = []
        if prefer_dependencies_early:
            lines.append("Aprendizaje operativo: conviene cargar dependencias temprano en tareas de cambio o debug.")
        if prefer_cloud_for_tasks:
            lines.append(
                "Aprendizaje operativo: cloud_fallback ayudo en tareas complejas o "
                "historicamente costosas; "
                "solo preferirlo si la politica local-first vigente lo permite."
            )
        if dominant_task_type and dominant_task_type != "general":
            lines.append(f"Aprendizaje operativo: el tipo de tarea dominante reciente es `{dominant_task_type}`.")
        risky = sorted(module_risk_scores.items(), key=lambda item: (-item[1], item[0]))[:3]
        if risky:
            formatted = ", ".join(f"{path} ({score:.2f})" for path, score in risky)
            lines.append(f"Modulos con riesgo historico alto: {formatted}.")
        regressions = [(path, count) for path, count in regression_flags if count > 0][:3]
        if regressions:
            formatted = ", ".join(f"{path} ({count}x)" for path, count in regressions)
            lines.append(f"Modulos con regresion repair->fail detectada: {formatted}.")
        return lines
