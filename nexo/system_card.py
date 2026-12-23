from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from nexo.learning import LearningProfile
from nexo.storage import JsonlStore, atomic_write_text


class SystemCardGenerator:
    def generate(
        self,
        workflow_store: JsonlStore,
        reflection_store: JsonlStore,
        learning_profile: LearningProfile,
        project_name: str,
        target_path: Path,
    ) -> Path:
        workflow_rows = workflow_store.read_all()[-200:]
        reflection_rows = reflection_store.read_all()[-6:]
        benchmark_rows = self._load_benchmark_rows(target_path.parent / "benchmarks" / "results.jsonl")
        total = max(1, len(workflow_rows))
        revise_rate = sum(str(row.get("validation_status", "")).upper() == "REVISE" for row in workflow_rows) / total
        rollback_rate = (
            sum(
                str((row.get("runtime_task_state") or {}).get("status", "")).lower() == "rolled_back"
                for row in workflow_rows
                if isinstance(row.get("runtime_task_state"), dict)
            )
            / total
        )
        cloud_rate = sum(str(row.get("model_alias", "")) == "cloud_fallback" for row in workflow_rows) / total
        effort_distribution = Counter(str(row.get("reasoning_effort_used", "medium")) for row in workflow_rows)
        risky_modules = sorted(learning_profile.module_risk_scores.items(), key=lambda item: (-item[1], item[0]))[:5]

        lines = [
            f"# System Card - {project_name}",
            "",
            "## Vision general del sistema",
            "- Agente local-first con routing, retrieval, pipeline iterativo, validacion y aprendizaje persistente.",
            "",
            "## KPIs de los ultimos 7 dias",
            f"- Tasa de revisiones forzadas: {revise_rate:.1%}",
            f"- Tasa de rollbacks: {rollback_rate:.1%}",
            f"- Tasa de escalado a cloud_fallback: {cloud_rate:.1%}",
            "- Distribucion de reasoning_effort: "
            + ", ".join(f"{key}={value}" for key, value in sorted(effort_distribution.items()))
            or "sin datos",
            "",
            "## Modulos con mayor riesgo historico",
        ]
        lines.extend(f"- {path}: {score:.2f}" for path, score in risky_modules)
        if not risky_modules:
            lines.append("- Sin riesgo historico consolidado.")
        lines.extend(["", "## Patrones detectados"])
        for row in reflection_rows:
            optimization = str(row.get("optimization", "")).strip()
            if optimization:
                lines.append(f"- {optimization}")
        if len(lines) == 0 or lines[-1] == "## Patrones detectados":
            lines.append("- Sin patrones recientes consolidados.")
        lines.extend(["", "## Benchmarks recientes"])
        if benchmark_rows:
            recent = benchmark_rows[-5:]
            average = sum(float(row.get("score", 0.0) or 0.0) for row in recent) / max(1, len(recent))
            lines.append(f"- Score promedio reciente: {average:.1f}/10")
            for row in recent:
                lines.append(f"- {row.get('benchmark_name', 'fixture')}: {float(row.get('score', 0.0) or 0.0):.1f}/10")
        else:
            lines.append("- Sin benchmarks ejecutados aun.")
        lines.extend(["", "## Limitaciones conocidas"])
        lines.append("- Los KPIs dependen de la calidad de workflow_trace.jsonl y de la cobertura de validaciones.")
        rendered = "\n".join(lines[:200])
        atomic_write_text(target_path, rendered)
        return target_path

    @staticmethod
    def _load_benchmark_rows(path: Path) -> list[dict[str, object]]:
        if not path.exists():
            return []
        rows: list[dict[str, object]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                rows.append(payload)
        return rows
