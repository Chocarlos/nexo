from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from nexo.execution_isolation import ExecutionIsolation
from nexo.graph_navigation import GraphNavigator, NavLocation
from nexo.lsp.capabilities import LspCapabilityDetector, language_for_path
from nexo.lsp.diagnostics import LspDiagnosticsProvider
from nexo.lsp.hover import HoverProviderPort, resolve_hover
from nexo.lsp.models import LspCapabilityReport, LspQueryResult
from nexo.risk_policy import ProjectRiskPolicy

if TYPE_CHECKING:
    from nexo.code_graph import CodeKnowledgeGraph


class LspManager:
    """Single entry point for LSP-style queries with safe degradation.

    Contract guarantees:
    - never raises for "no server"; returns a result with available=False;
    - diagnostics work one-shot when pyright/basedpyright is installed;
    - navigation queries (definition/references/workspace+document symbols) are answered by the
      code graph when it is ready (no language server, no subprocess: the graph IS the index);
      without a ready graph, and for hover, they degrade to a clear unavailable result so callers
      fall back to RAG/textual search;
    - validation level 4 can ask is_lsp_available() and degrade with reason.
    """

    def __init__(
        self,
        project_root: Path,
        *,
        detector: LspCapabilityDetector | None = None,
        diagnostics_provider: LspDiagnosticsProvider | None = None,
        risk_policy: ProjectRiskPolicy | None = None,
        isolation: ExecutionIsolation | None = None,
        code_graph: CodeKnowledgeGraph | None = None,
        hover_provider: HoverProviderPort | None = None,
    ) -> None:
        self.project_root = Path(project_root)
        self.code_graph = code_graph
        self.detector = detector or LspCapabilityDetector()
        self._risk_policy = risk_policy
        self._isolation = isolation
        self._hover_provider = hover_provider
        # Informe #25 1.2: el perfil de riesgo y el aislamiento viajan con el
        # manager para que tsc/pyright no corran en host en un repo untrusted.
        self.diagnostics = diagnostics_provider or LspDiagnosticsProvider(
            self.project_root,
            detector=self.detector,
            risk_policy=risk_policy,
            isolation=isolation,
        )

    # --- capability / availability -------------------------------------
    def get_lsp_capabilities(self) -> LspCapabilityReport:
        return self.detector.report()

    def is_lsp_available(self, language_or_path: str = "python") -> bool:
        return self.detector.is_available(language_or_path)

    # --- diagnostics ----------------------------------------------------
    def get_diagnostics(self, path: str) -> LspQueryResult:
        ok, diagnostics, reason = self.diagnostics.get_diagnostics(path)
        return LspQueryResult(
            available=ok,
            kind="diagnostics",
            payload=diagnostics,
            fallback_reason="" if ok else reason,
        )

    def get_workspace_diagnostics(self) -> LspQueryResult:
        ok, diagnostics, reason = self.diagnostics.get_workspace_diagnostics()
        return LspQueryResult(
            available=ok,
            kind="workspace_diagnostics",
            payload=diagnostics,
            fallback_reason="" if ok else reason,
        )

    # --- navigation (graph-backed; degrade safely) -----------------------
    def navigator(self) -> GraphNavigator | None:
        """Navegador sobre el grafo si esta listo; None si no hay grafo o aun se construye."""
        graph = self.code_graph
        if graph is None or not graph.is_ready():
            return None
        return GraphNavigator(graph, self.project_root)

    def goto_definition(self, path: str, line: int, column: int) -> LspQueryResult:
        navigator = self.navigator()
        if navigator is None:
            return self._unavailable_nav("definition", path)
        return self._nav_result("definition", navigator.goto_definition(path, line, column))

    def find_references(self, symbol_or_path: str, line: int = 0, column: int = 0) -> LspQueryResult:
        navigator = self.navigator()
        if navigator is None:
            return self._unavailable_nav("references", symbol_or_path)
        return self._nav_result("references", navigator.find_references(symbol_or_path, line, column))

    def workspace_symbols(self, query: str) -> LspQueryResult:
        navigator = self.navigator()
        if navigator is None:
            return self._unavailable_nav("workspace_symbols", query)
        return self._nav_result("workspace_symbols", navigator.workspace_symbols(query))

    def document_symbols(self, path: str) -> LspQueryResult:
        navigator = self.navigator()
        if navigator is None:
            return self._unavailable_nav("document_symbols", path)
        return self._nav_result("document_symbols", navigator.document_symbols(path))

    def hover(self, path: str, line: int, column: int) -> LspQueryResult:
        return resolve_hover(
            self.project_root,
            path,
            line,
            column,
            detector=self.detector,
            code_graph=self.code_graph,
            hover_provider=self._hover_provider,
            risk_policy=self._risk_policy,
            isolation=self._isolation,
        )

    @staticmethod
    def _nav_result(kind: str, locations: tuple[NavLocation, ...]) -> LspQueryResult:
        return LspQueryResult(
            available=True,
            kind=kind,
            payload=tuple(location.to_dict() for location in locations),
            fallback_reason=""
            if locations
            else "sin resultados en el grafo de codigo; probar busqueda textual/RAG como complemento",
        )

    def _unavailable_nav(self, kind: str, target: str) -> LspQueryResult:
        language = language_for_path(target) or "python"
        status = self.detector.server_for(language)
        if not status.available:
            reason = status.reason or "language server no disponible"
        else:
            reason = f"{kind} no soportado por la capa LSP one-shot; usar busqueda RAG/textual como fallback"
        return LspQueryResult(available=False, kind=kind, payload=(), fallback_reason=reason)
