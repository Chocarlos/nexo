from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from nexo.inventory import ProjectInventory
from nexo.storage import atomic_write_text


@dataclass(frozen=True)
class MetaReflection:
    generated_at: str
    pattern_lines: tuple[str, ...] = ()
    module_risk_adjustments: tuple[tuple[str, float], ...] = ()
    intent_weight_overrides: tuple[tuple[str, tuple[tuple[str, float], ...]], ...] = ()
    recommended_actions: tuple[str, ...] = ()
    # Procedencia (provenance) del ciclo de sueno: ventana analizada y confianza.
    # Permite auditar por que el LearningProfile cambio de comportamiento.
    analyzed_workflows: int = 0
    analyzed_reflections: int = 0
    analyzed_memories: int = 0
    confidence: float = 0.0

    @property
    def summary_lines(self) -> tuple[str, ...]:
        return self.pattern_lines

    def to_dict(self) -> dict[str, object]:
        return {
            "generated_at": self.generated_at,
            "pattern_lines": list(self.pattern_lines),
            "module_risk_adjustments": [{"path": path, "score": score} for path, score in self.module_risk_adjustments],
            "intent_weight_overrides": [
                {
                    "intent": intent,
                    "weights": [{"category": category, "weight": weight} for category, weight in weights],
                }
                for intent, weights in self.intent_weight_overrides
            ],
            "recommended_actions": list(self.recommended_actions),
            "analyzed_workflows": self.analyzed_workflows,
            "analyzed_reflections": self.analyzed_reflections,
            "analyzed_memories": self.analyzed_memories,
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> MetaReflection:
        def _int(key: str) -> int:
            raw = payload.get(key, 0)
            if isinstance(raw, bool):
                return int(raw)
            if isinstance(raw, (int, float, str)):
                try:
                    return int(raw)
                except (TypeError, ValueError):
                    return 0
            return 0

        raw_confidence = payload.get("confidence", 0.0)
        if isinstance(raw_confidence, (int, float, str)):
            try:
                confidence = float(raw_confidence)
            except (TypeError, ValueError):
                confidence = 0.0
        else:
            confidence = 0.0
        return cls(
            generated_at=str(payload.get("generated_at", "")),
            pattern_lines=tuple(str(item) for item in payload.get("pattern_lines", []) or []),
            module_risk_adjustments=tuple(
                (str(item.get("path", "")), float(item.get("score", 0.0) or 0.0))
                for item in payload.get("module_risk_adjustments", []) or []
                if isinstance(item, dict) and str(item.get("path", "")).strip()
            ),
            intent_weight_overrides=tuple(
                (
                    str(item.get("intent", "")),
                    tuple(
                        (str(weight.get("category", "")), float(weight.get("weight", 0.0) or 0.0))
                        for weight in item.get("weights", []) or []
                        if isinstance(weight, dict) and str(weight.get("category", "")).strip()
                    ),
                )
                for item in payload.get("intent_weight_overrides", []) or []
                if isinstance(item, dict) and str(item.get("intent", "")).strip()
            ),
            recommended_actions=tuple(str(item) for item in payload.get("recommended_actions", []) or []),
            analyzed_workflows=_int("analyzed_workflows"),
            analyzed_reflections=_int("analyzed_reflections"),
            analyzed_memories=_int("analyzed_memories"),
            confidence=confidence,
        )


class MetaReflector:
    def __init__(self, *, inventory: ProjectInventory, target_file: Path) -> None:
        self.inventory = inventory
        self.target_file = target_file

    def analyze_traces(
        self,
        *,
        workflow_rows: list[dict[str, object]],
        reflection_rows: list[dict[str, object]],
        memory_rows: list[dict[str, object]],
    ) -> MetaReflection:
        inventory_paths = {entry.path for entry in self.inventory.snapshot.files}
        issue_paths = self._issue_path_counts(workflow_rows, inventory_paths)
        blocked_reasons = Counter(
            str(row.get("blocked_reason", "")).strip()
            for row in workflow_rows
            if str(row.get("blocked_reason", "")).strip()
        )
        plan_failures = sum(
            "planner" in str(row.get("blocked_reason", "")).lower()
            or "planner" in " ".join(str(item) for item in row.get("validation_issues", []) or []).lower()
            for row in workflow_rows
        )
        self_revision_rate = sum(
            list(row.get("workflow_nodes", [])).count("self_revision") >= 1 for row in workflow_rows
        )
        reflection_routes = Counter(
            str(row.get("route_reason", "")).strip()
            for row in reflection_rows
            if str(row.get("route_reason", "")).strip()
        )
        user_preference_hits = sum(
            "espanol" in str(row.get("user", "")).lower() or "español" in str(row.get("user", "")).lower()
            for row in memory_rows
        )

        pattern_lines: list[str] = []
        if plan_failures >= 2:
            pattern_lines.append(
                "Meta-reflexion: hubo bloqueos repetidos del planner; conviene mantener fallbacks deterministas y pasos read-only iniciales."
            )
        if self_revision_rate >= 3:
            pattern_lines.append(
                "Meta-reflexion: la tasa de auto-revision reciente fue alta; reforzar evidencia local antes de responder evita ciclos de correccion."
            )
        for reason, total in blocked_reasons.most_common(3):
            if total >= 2:
                pattern_lines.append(f"Meta-reflexion: bloqueo recurrente `{reason}` observado {total} veces.")
        if user_preference_hits >= 1:
            pattern_lines.append(
                "Meta-reflexion: mantener espanol como idioma operativo por defecto sigue alineado con el uso real."
            )
        if reflection_routes:
            route, total = reflection_routes.most_common(1)[0]
            if route and total >= 2:
                pattern_lines.append(f"Meta-reflexion: la clase de tarea mas persistente fue `{route}`.")

        module_risk_adjustments = tuple(
            (path, round(min(1.0, 0.35 + total * 0.15), 4)) for path, total in issue_paths.most_common(6) if total >= 2
        )
        category_weights = self._category_weight_overrides(module_risk_adjustments)
        recommended_actions = tuple(
            dict.fromkeys(
                [
                    *(f"priorizar verificacion en {path}" for path, _ in module_risk_adjustments[:3]),
                    "revisar workflow_trace.jsonl antes de grandes refactors" if workflow_rows else "",
                ]
            )
        )

        # Confianza determinista: fuerza de la senal mas repetida sobre la ventana,
        # con un pequeno bono si hay varios patrones consolidados. Acotada a [0, 1].
        strongest = issue_paths.most_common(1)
        max_hits = strongest[0][1] if strongest else 0
        window = max(1, len(workflow_rows))
        confidence = round(min(1.0, (max_hits / window) + (0.1 if len(pattern_lines) >= 2 else 0.0)), 4)

        return MetaReflection(
            generated_at=datetime.now().isoformat(timespec="seconds"),
            pattern_lines=tuple(pattern_lines),
            module_risk_adjustments=module_risk_adjustments,
            intent_weight_overrides=category_weights,
            recommended_actions=tuple(item for item in recommended_actions if item),
            analyzed_workflows=len(workflow_rows),
            analyzed_reflections=len(reflection_rows),
            analyzed_memories=len(memory_rows),
            confidence=confidence,
        )

    def load(self) -> MetaReflection | None:
        if not self.target_file.exists():
            return None
        try:
            payload = json.loads(self.target_file.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        return MetaReflection.from_dict(payload)

    def persist(self, reflection: MetaReflection) -> Path:
        atomic_write_text(
            self.target_file,
            json.dumps(reflection.to_dict(), ensure_ascii=False, indent=2),
        )
        return self.target_file

    @staticmethod
    def _issue_path_counts(
        workflow_rows: list[dict[str, object]],
        inventory_paths: set[str],
    ) -> Counter[str]:
        counts: Counter[str] = Counter()
        lowered_inventory = {path.lower(): path for path in inventory_paths}
        for row in workflow_rows:
            # NEXO-AUDIT-020: el riesgo por modulo se cuenta SOLO desde campos
            # estructurados (validation_issues + blocked_reason). El response_preview
            # (texto libre del modelo) se excluye: una mencion artificial de una ruta
            # en prosa no debe inflar el riesgo de ese modulo (memory poisoning).
            issues = [str(item).lower() for item in row.get("validation_issues", []) or []]
            blocked_reason = str(row.get("blocked_reason", "")).lower()
            haystack = "\n".join([*issues, blocked_reason])
            for lowered_path, original in lowered_inventory.items():
                if lowered_path in haystack or Path(lowered_path).name in haystack:
                    counts[original] += 1
        return counts

    def _category_weight_overrides(
        self,
        module_risk_adjustments: tuple[tuple[str, float], ...],
    ) -> tuple[tuple[str, tuple[tuple[str, float], ...]], ...]:
        if not module_risk_adjustments:
            return ()
        by_path = self.inventory.snapshot.by_path()
        category_scores: dict[str, float] = {}
        for path, score in module_risk_adjustments:
            entry = by_path.get(path)
            if not entry:
                continue
            category_scores[entry.category] = max(category_scores.get(entry.category, 0.0), min(0.22, score * 0.2))
        if not category_scores:
            return ()
        weights = tuple((category, round(value, 4)) for category, value in sorted(category_scores.items()))
        return tuple((intent, weights) for intent in ("debug", "review", "function"))
