from __future__ import annotations

from collections import Counter
from pathlib import Path

from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager
from nexo.storage import atomic_write_text


class DeepRepoAnalyzer:
    def __init__(
        self,
        *,
        project_context: ProjectContextManager,
        inventory: ProjectInventory,
    ) -> None:
        self.project_context = project_context
        self.inventory = inventory

    def generate(self) -> Path:
        report = self.render()
        target = self.project_context.profile.artifacts_dir / "deep_analysis.md"
        atomic_write_text(target, report)
        return target

    def render(self) -> str:
        """Render analysis after refreshing inventory, without writing artifacts."""
        self.inventory.refresh()
        return self.render_current_snapshot()

    def render_current_snapshot(self) -> str:
        """Render analysis from the current inventory snapshot without writing files."""
        return self._build_report()

    def _build_report(self) -> str:
        snapshot = self.inventory.snapshot
        dependency_edges = self._dependency_edges()
        dead_code_candidates = self._dead_code_candidates(dependency_edges)
        naming_issues = self._naming_inconsistencies()
        architecture_patterns = self._architecture_patterns(dependency_edges)

        body = [
            f"# Deep Analysis - {self.project_context.profile.project_name}",
            "",
            f"- Proyecto: {self.project_context.profile.root_path}",
            f"- Archivos indexados: {len(snapshot.files)}",
            f"- Entry points: {', '.join(snapshot.entry_points) or 'ninguno'}",
            f"- Configs: {', '.join(snapshot.configs[:8]) or 'ninguna'}",
            "",
            "## Grafo de dependencias locales",
        ]
        body.extend(
            f"- {edge}" for edge in dependency_edges[:20] or ["- No se detectaron dependencias locales claras."]
        )
        body.extend(["", "## Codigo posiblemente aislado"])
        body.extend(
            f"- {item}"
            for item in dead_code_candidates[:10] or ["- No se detectaron modulos aislados con esta heuristica."]
        )
        body.extend(["", "## Inconsistencias de naming"])
        body.extend(
            f"- {item}" for item in naming_issues[:10] or ["- No se encontraron inconsistencias relevantes de naming."]
        )
        body.extend(["", "## Patrones arquitectonicos"])
        body.extend(f"- {item}" for item in architecture_patterns[:10] or ["- No se detectaron patrones fuertes."])
        return "\n".join(body)

    def _dependency_edges(self) -> list[str]:
        module_to_path = self._module_to_path()
        edges: list[str] = []
        for entry in self.inventory.snapshot.files:
            source_module = self._module_name_from_path(entry.path)
            if not source_module:
                continue
            for dependency in entry.dependencies:
                target_path = module_to_path.get(dependency)
                if not target_path:
                    continue
                edges.append(f"{entry.path} -> {target_path}")
        return sorted(set(edges))

    def _dead_code_candidates(self, dependency_edges: list[str]) -> list[str]:
        incoming: Counter[str] = Counter()
        entry_points = set(self.inventory.snapshot.entry_points)
        tests = set(self.inventory.snapshot.tests)
        for edge in dependency_edges:
            _, target = edge.split(" -> ", 1)
            incoming[target] += 1

        candidates: list[str] = []
        for entry in self.inventory.snapshot.files:
            if entry.path in entry_points or entry.path in tests:
                continue
            if entry.category != "source":
                continue
            if incoming.get(entry.path, 0) == 0 and entry.importance != "critical":
                candidates.append(f"{entry.path} no recibe imports locales directos; revisar si esta huérfano.")
        return candidates

    def _naming_inconsistencies(self) -> list[str]:
        issues: list[str] = []
        for entry in self.inventory.snapshot.files:
            file_name = Path(entry.path).name
            stem = Path(entry.path).stem
            if "-" in file_name:
                issues.append(f"{entry.path} usa guiones en el nombre de archivo.")
            if any(char.isupper() for char in stem) and entry.path.endswith((".py", ".js", ".ts", ".tsx")):
                issues.append(f"{entry.path} rompe la convención snake_case/kebab-case dominante.")
        return issues

    def _architecture_patterns(self, dependency_edges: list[str]) -> list[str]:
        patterns: list[str] = []
        snapshot = self.inventory.snapshot
        if snapshot.entry_points:
            patterns.append(f"Entry points detectados: {', '.join(snapshot.entry_points[:5])}.")
        if snapshot.key_folders:
            patterns.append(f"Carpetas nucleares: {', '.join(snapshot.key_folders[:6])}.")
        module_usage: Counter[str] = Counter()
        for edge in dependency_edges:
            source, _ = edge.split(" -> ", 1)
            top_folder = source.split("/", 1)[0]
            module_usage[top_folder] += 1
        for folder, total in module_usage.most_common(3):
            patterns.append(f"El folder `{folder}` concentra {total} dependencias locales.")
        if snapshot.tests:
            patterns.append(f"El repo incluye {len(snapshot.tests)} tests indexados.")
        return patterns

    def _module_to_path(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for entry in self.inventory.snapshot.files:
            module_name = self._module_name_from_path(entry.path)
            if module_name:
                mapping[module_name] = entry.path
        return mapping

    @staticmethod
    def _module_name_from_path(path: str) -> str:
        normalized = path.replace("\\", "/")
        if not normalized.endswith(".py"):
            return ""
        if normalized == "__init__.py":
            return ""
        if normalized.endswith("/__init__.py"):
            normalized = normalized[: -len("/__init__.py")]
        else:
            normalized = normalized[:-3]
        return normalized.replace("/", ".").strip(".")
