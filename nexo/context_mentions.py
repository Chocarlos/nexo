"""@-mention parser and resolver for context selection (GAP-NEXO-002).

Turns ``@file:/@folder:/@symbol:/@diff/@current`` mentions in a prompt into
``ContextItem``s (GAP-NEXO-001), so the CLI/composer can build a context bundle
with chips. Reuses the workspace fence (``ProjectContextManager.resolve_path``
via ``AttachmentResolver``) and the project inventory for symbol lookup, with an
honest fallback when a symbol/diff/current source is unavailable (no mock).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from nexo.context_items import (
    AttachmentResolver,
    ContextBundle,
    ContextItem,
    ContextKind,
    ContextOrigin,
    ContextSelection,
    ContextSelectionSpec,
    ExtractionStatus,
    RedactionStatus,
    TrustLevel,
    new_context_id,
)
from nexo.risk_policy import ProjectRiskPolicy

if TYPE_CHECKING:  # pragma: no cover - typing only
    from nexo.inventory import IndexFileEntry, ProjectInventory
    from nexo.project_context import ProjectContextManager

# Quoted locators use JSON string escaping, as emitted by the Desktop composer.
# Keep the legacy unquoted syntax and aliases (dir->folder, sym->symbol).
_QUOTED_LOCATOR = r'"(?:\\[^\r\n]|[^"\\\r\n])*"'
MENTION_RE = re.compile(
    r"(?<![\w@])@(?:"
    r"(?P<kind>file|folder|dir|symbol|sym|diff|current)\b"
    rf"(?::(?:(?P<quoted>{_QUOTED_LOCATOR})|(?P<loc>[^\s\"]+)))?(?!:)"
    rf"|(?P<file_quoted>{_QUOTED_LOCATOR}))",
    re.IGNORECASE,
)

_KIND_ALIASES = {
    "file": ContextKind.FILE.value,
    "folder": ContextKind.FOLDER.value,
    "dir": ContextKind.FOLDER.value,
    "symbol": ContextKind.SYMBOL.value,
    "sym": ContextKind.SYMBOL.value,
    "diff": ContextKind.DIFF.value,
    "current": "current",
}

_SYMBOL_PREVIEW_MAX_CHARS = 8_000


def parse_mentions(text: str) -> ContextSelection:
    """Extract an ordered, de-duplicated set of selection specs from text."""
    specs: list[ContextSelectionSpec] = []
    seen: set[tuple[str, str]] = set()
    for match in MENTION_RE.finditer(str(text or "")):
        kind = _KIND_ALIASES[(match.group("kind") or "file").lower()]
        quoted = match.group("quoted") or match.group("file_quoted")
        if quoted:
            try:
                locator = json.loads(quoted)
            except ValueError:
                continue
        else:
            # Quita puntuacion de la frase, preservandola dentro de comillas.
            locator = (match.group("loc") or "").strip().rstrip(".,;:!?")
        key = (kind, locator)
        if key in seen:
            continue
        seen.add(key)
        specs.append(ContextSelectionSpec(kind=kind, locator=locator))
    return ContextSelection(specs=tuple(specs))


def strip_mentions(text: str) -> str:
    """Remove mentions from the prompt, leaving the clean objective text."""
    return re.sub(r"\s{2,}", " ", MENTION_RE.sub("", str(text or ""))).strip()


@dataclass(frozen=True)
class SymbolHit:
    name: str
    path: str
    line_range: tuple[int, int]
    kind: str
    summary: str = ""


def lookup_symbols(entries: Sequence[IndexFileEntry], name: str) -> list[SymbolHit]:
    """Find symbols by name across inventory chunk references (duck-typed).

    Ranking: exact label match first, then method match (``Class.name``), then
    substring. Works off the inventory (always built) so it does not depend on
    the optional Graph Layer being ready.
    """
    target = name.strip()
    if not target:
        return []
    exact: list[SymbolHit] = []
    method: list[SymbolHit] = []
    partial: list[SymbolHit] = []
    for entry in entries:
        for ref in getattr(entry, "chunk_refs", ()) or ():
            label = str(getattr(ref, "label", ""))
            if not label:
                continue
            hit = SymbolHit(
                name=label,
                path=str(getattr(ref, "file_path", "")),
                line_range=(int(getattr(ref, "start_line", 0)), int(getattr(ref, "end_line", 0))),
                kind=str(getattr(ref, "kind", "")),
                summary=str(getattr(ref, "summary", "")),
            )
            if label == target:
                exact.append(hit)
            elif label.split(".")[-1] == target or label.endswith(f".{target}"):
                method.append(hit)
            elif target.lower() in label.lower():
                partial.append(hit)
    return [*exact, *method, *partial]


class ContextMentionResolver:
    """Resolve parsed mentions into ContextItems through the workspace fence.

    ``diff_provider``/``current_provider`` are optional callables the host
    (composer / git layer) injects; when absent, ``@diff``/``@current`` resolve
    to an honest UNSUPPORTED item rather than a fabricated one.
    """

    def __init__(
        self,
        ctx_manager: ProjectContextManager,
        *,
        attachment_resolver: AttachmentResolver | None = None,
        inventory: ProjectInventory | None = None,
        symbol_entries: Sequence[IndexFileEntry] | None = None,
        diff_provider: Callable[[], str] | None = None,
        current_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self._ctx = ctx_manager
        self._att = attachment_resolver or AttachmentResolver(ctx_manager)
        self._inventory = inventory
        self._symbol_entries = symbol_entries
        self._diff_provider = diff_provider
        self._current_provider = current_provider

    # -- public -------------------------------------------------------------

    def resolve(self, text: str, *, turn_id: str = "") -> tuple[ContextBundle, str]:
        """Parse mentions in ``text`` and return (bundle, cleaned_objective)."""
        selection = parse_mentions(text)
        items = [self.resolve_spec(spec, turn_id=turn_id) for spec in selection.specs]
        bundle = ContextBundle.create(tuple(items), source="mentions")
        return bundle, strip_mentions(text)

    def resolve_spec(self, spec: ContextSelectionSpec, *, turn_id: str = "") -> ContextItem:
        if spec.kind == ContextKind.FILE.value:
            return self._resolve_file(spec.locator, turn_id)
        if spec.kind == ContextKind.FOLDER.value:
            return self._resolve_folder(spec.locator, turn_id)
        if spec.kind == ContextKind.SYMBOL.value:
            return self._resolve_symbol(spec.locator, turn_id)
        if spec.kind == ContextKind.DIFF.value:
            return self._resolve_diff(turn_id)
        if spec.kind == "current":
            return self._resolve_current(turn_id)
        return self._failed(ContextKind.TEXT.value, spec.locator or spec.kind, "mencion no reconocida", turn_id)

    # -- handlers -----------------------------------------------------------

    def _resolve_file(self, locator: str, turn_id: str) -> ContextItem:
        if not locator:
            return self._failed(ContextKind.FILE.value, "@file", "@file requiere una ruta", turn_id)
        path = self._resolve_path_hint(locator)
        try:
            return self._att.resolve_file(path, turn_id=turn_id, origin=ContextOrigin.MENTION.value)
        except ValueError as exc:  # workspace fence / traversal
            return self._failed(ContextKind.FILE.value, locator, f"ruta rechazada: {exc}", turn_id)
        except FileNotFoundError:
            return self._failed(ContextKind.FILE.value, locator, "archivo inexistente", turn_id)

    def _resolve_folder(self, locator: str, turn_id: str) -> ContextItem:
        if not locator:
            return self._failed(ContextKind.FOLDER.value, "@folder", "@folder requiere una ruta", turn_id)
        try:
            return self._att.resolve_folder(locator, turn_id=turn_id, origin=ContextOrigin.MENTION.value)
        except ValueError as exc:
            return self._failed(ContextKind.FOLDER.value, locator, f"ruta rechazada: {exc}", turn_id)
        except FileNotFoundError:
            return self._failed(ContextKind.FOLDER.value, locator, "carpeta inexistente", turn_id)

    def _resolve_symbol(self, name: str, turn_id: str) -> ContextItem:
        if not name:
            return self._failed(ContextKind.SYMBOL.value, "@symbol", "@symbol requiere un nombre", turn_id)
        hits = lookup_symbols(self._entries(), name)
        if not hits:
            item = self._att.resolve_symbol(name, turn_id=turn_id)
            return replace(
                item,
                extraction_status=ExtractionStatus.UNSUPPORTED.value,
                metadata={"note": "simbolo no resuelto (indice/grafo sin coincidencia)"},
            )
        top = hits[0]
        try:
            path = self._ctx.resolve_path(top.path)
        except ValueError as exc:
            return self._failed(ContextKind.SYMBOL.value, name, f"ruta rechazada: {exc}", turn_id)
        if ProjectRiskPolicy.is_sensitive_path(path.relative_to(self._ctx.root_path).as_posix()):
            item = self._att.resolve_symbol(top.name, path=top.path, turn_id=turn_id)
            return replace(
                item,
                redaction_status=RedactionStatus.BLOCKED.value,
                extraction_status=ExtractionStatus.METADATA_ONLY.value,
                metadata={"blocked_reason": "fuente sensible; requiere aprobacion explicita"},
            )
        preview = self._symbol_preview(top)
        item = self._att.resolve_symbol(
            top.name, path=top.path, line_range=top.line_range, preview=preview, turn_id=turn_id
        )
        if len(hits) > 1:
            item = replace(
                item,
                metadata={
                    **item.metadata,
                    "ambiguous": True,
                    "candidates": [f"{h.path}::{h.name}" for h in hits[:5]],
                    "warning": "simbolo ambiguo; se eligio el primer candidato",
                },
            )
        return item

    def _resolve_diff(self, turn_id: str) -> ContextItem:
        if self._diff_provider is None:
            return self._failed(ContextKind.DIFF.value, "@diff", "sin proveedor de diff disponible", turn_id)
        diff_text = self._diff_provider() or ""
        if not diff_text.strip():
            return self._failed(ContextKind.DIFF.value, "@diff", "no hay cambios en el diff actual", turn_id)
        return self._att.resolve_diff(diff_text, turn_id=turn_id)

    def _resolve_current(self, turn_id: str) -> ContextItem:
        if self._current_provider is None:
            return self._failed(ContextKind.FILE.value, "@current", "sin archivo actual (no hay editor)", turn_id)
        current = self._current_provider()
        if not current:
            return self._failed(ContextKind.FILE.value, "@current", "sin archivo actual seleccionado", turn_id)
        return self._resolve_file(current, turn_id)

    # -- helpers ------------------------------------------------------------

    def _entries(self) -> Sequence[IndexFileEntry]:
        if self._symbol_entries is not None:
            return self._symbol_entries
        if self._inventory is not None:
            try:
                return self._inventory.snapshot.files
            except (AttributeError, FileNotFoundError):  # pragma: no cover - inventory not built
                return ()
        return ()

    def _resolve_path_hint(self, locator: str) -> str:
        """If the locator is not an exact workspace file, try to match an
        inventory entry whose path ends with it (e.g. ``@file:core.py``)."""
        normalized = locator.replace("\\", "/")
        target = self._ctx.root_path / normalized
        if target.exists():
            return normalized
        for entry in self._entries():
            entry_path = str(getattr(entry, "path", "")).replace("\\", "/")
            if entry_path == normalized or entry_path.endswith(f"/{normalized}"):
                return entry_path
        return normalized

    def _symbol_preview(self, hit: SymbolHit) -> str:
        try:
            _, content = self._ctx.read_text_file(hit.path, max_chars=_SYMBOL_PREVIEW_MAX_CHARS)
        except (ValueError, FileNotFoundError, OSError):
            return hit.summary
        lines = content.splitlines()
        start = max(0, hit.line_range[0] - 1)
        end = max(start, hit.line_range[1])
        excerpt = "\n".join(lines[start:end]) if lines else ""
        return excerpt or hit.summary

    def _failed(self, kind: str, name: str, reason: str, turn_id: str) -> ContextItem:
        # El locator puede ser un token-like (secreto): redactarlo para que no quede
        # crudo en el chip/metadata de un item fallido (GAP-NEXO-002/006).
        from nexo.redaction import redact_sensitive_text

        safe_name = redact_sensitive_text(str(name)) or "(mencion invalida)"
        return ContextItem(
            id=new_context_id(),
            kind=kind,
            origin=ContextOrigin.MENTION.value,
            display_name=safe_name,
            turn_id=turn_id,
            trust_level=TrustLevel.WORKSPACE.value,
            redaction_status=RedactionStatus.CLEAN.value,
            extraction_status=ExtractionStatus.FAILED.value,
            metadata={"error": redact_sensitive_text(str(reason))},
            provenance={"resolver": "mention", "turn_id": turn_id},
        )
