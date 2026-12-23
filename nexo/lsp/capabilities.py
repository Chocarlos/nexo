from __future__ import annotations

import shutil
from pathlib import Path

from nexo.lsp.models import LspCapabilityReport, ServerStatus

# language -> ordered candidate executables (first found wins)
_LANGUAGE_SERVERS: dict[str, tuple[str, ...]] = {
    "python": ("basedpyright", "pyright", "pyright-langserver"),
    "typescript": ("typescript-language-server",),
    "javascript": ("typescript-language-server",),
    "html": ("vscode-html-language-server",),
    "css": ("vscode-css-language-server",),
    "json": ("vscode-json-language-server",),
    "yaml": ("yaml-language-server",),
}

_EXTENSION_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "css",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".md": "markdown",
    ".rs": "rust",
    ".go": "go",
}


def language_for_path(path: str) -> str:
    return _EXTENSION_LANGUAGE.get(Path(str(path)).suffix.lower(), "")


class LspCapabilityDetector:
    """Detects which language servers are installed.

    Pure probe: never installs anything, never requires a server to exist.
    A clean machine simply reports ``available=False`` with a reason.
    """

    def __init__(self, which=shutil.which) -> None:
        self._which = which

    def server_for(self, language: str) -> ServerStatus:
        normalized = str(language or "").strip().lower()
        if normalized == "json":
            # JSON is validated natively (stdlib) — always available.
            return ServerStatus(language="json", server="json-native", available=True)
        candidates = _LANGUAGE_SERVERS.get(normalized, ())
        if not candidates:
            return ServerStatus(
                language=normalized or "unknown",
                server="",
                available=False,
                reason="lenguaje sin language server soportado",
            )
        for candidate in candidates:
            if self._which(candidate):
                return ServerStatus(language=normalized, server=candidate, available=True)
        return ServerStatus(
            language=normalized,
            server=candidates[0],
            available=False,
            reason=f"language server no instalado ({', '.join(candidates)})",
        )

    def is_available(self, language_or_path: str) -> bool:
        language = language_or_path
        if "." in str(language_or_path) or "/" in str(language_or_path) or "\\" in str(language_or_path):
            language = language_for_path(language_or_path) or language_or_path
        return self.server_for(language).available

    def report(self) -> LspCapabilityReport:
        servers = tuple(self.server_for(language) for language in sorted(_LANGUAGE_SERVERS))
        available_servers = tuple(s for s in servers if s.available)
        if available_servers:
            return LspCapabilityReport(
                available=True,
                languages=tuple(sorted({s.language for s in available_servers})),
                servers=servers,
                fallback_reason=None,
            )
        return LspCapabilityReport(
            available=False,
            languages=(),
            servers=servers,
            fallback_reason=(
                "no se detecto ningun language server instalado; "
                "Nexo usara verificacion textual/RAG/test runner como fallback"
            ),
        )
