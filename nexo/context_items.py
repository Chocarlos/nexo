"""Central contract for any context that enters the agent (GAP-NEXO-001).

`ContextItem` is the single typed envelope for attachments and selected
context: pasted text, files, folders, symbols, URLs, PDFs, images, diffs,
snippets, reports, tool output and context inherited by subagents.

Design rules (from the capability-gap audit implementation blueprint):
- Reuse existing contracts, do not invent parallel ones: the frozen-dataclass +
  ``to_dict``/``from_dict`` idiom (``nexo.contracts``), ``utc_now``/``new_job_id``
  (``nexo.jobs``), ``RiskClass``/``is_sensitive_path`` (``nexo.risk_policy``),
  ``redact_sensitive_text``/``count_secrets`` (``nexo.redaction``) and the
  workspace fence ``ProjectContextManager.resolve_path`` (``nexo.project_context``).
- Never persist raw sensitive content: every text body is redacted before it is
  stored or previewed; ``content_ref`` points to a redacted blob, never inline raw.
- Large inputs are bounded by a token/byte budget; oversized inputs degrade to
  metadata-only instead of being loaded whole.
- ``.env``/secret-bearing sources are credential-guarded: blocked unless the
  caller explicitly opts in (which still redacts).
"""

from __future__ import annotations

import hashlib
import math
import mimetypes
import os
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.contracts import JsonDict
from nexo.jobs import new_job_id, utc_now
from nexo.redaction import count_secrets, redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy, RiskClass
from nexo.storage import _jsonl_lock_for, atomic_write_text

if TYPE_CHECKING:  # pragma: no cover - typing only
    from nexo.project_context import ProjectContextManager


# --- Enums (str-valued for stable JSON serialization) -----------------------


class ContextKind(str, Enum):
    TEXT = "text"
    FILE = "file"
    FOLDER = "folder"
    SYMBOL = "symbol"
    URL = "url"
    PDF = "pdf"
    IMAGE = "image"
    DIFF = "diff"
    SNIPPET = "snippet"
    REPORT = "report"
    TOOL_OUTPUT = "tool_output"
    INHERITED = "inherited"


class ContextOrigin(str, Enum):
    USER_PASTE = "user_paste"
    USER_ATTACH = "user_attach"
    MENTION = "mention"
    TOOL = "tool"
    SUBAGENT = "subagent"
    SYSTEM = "system"


class TrustLevel(str, Enum):
    TRUSTED = "trusted"
    WORKSPACE = "workspace"
    UNTRUSTED = "untrusted"
    EXTERNAL = "external"


class ExtractionStatus(str, Enum):
    PENDING = "pending"
    EXTRACTED = "extracted"
    TRUNCATED = "truncated"
    METADATA_ONLY = "metadata_only"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


class RedactionStatus(str, Enum):
    PENDING = "pending"
    CLEAN = "clean"  # scanned, no secrets found
    REDACTED = "redacted"  # secrets found and removed
    BLOCKED = "blocked"  # sensitive source; needs explicit approval to attach


# Hard limits. Conservative defaults; callers may pass a tighter budget.
DEFAULT_MAX_ITEM_BYTES = 512_000  # 500 KiB per item before metadata-only
DEFAULT_MAX_BUNDLE_TOKENS = 7_000  # mirrors config.max_context_tokens
PREVIEW_MAX_CHARS = 2_000


def new_context_id() -> str:
    """Stable id with the project's ``<prefix>_<12hex>`` shape (reuses jobs)."""
    return new_job_id("ctx")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Un nombre de blob es SIEMPRE un hash hex: cualquier otra cosa (p.ej. "../x")
# podria escapar de blobs/ -> path traversal. Se valida antes de tocar el disco.
_BLOB_NAME_RE = re.compile(r"^[0-9a-fA-F]{1,128}$")


def _safe_blob_name(name: object) -> str:
    candidate = str(name).strip()
    if not _BLOB_NAME_RE.match(candidate):
        raise ValueError(f"nombre de blob invalido (debe ser hash hex): {name!r}")
    return candidate


def _scrub_mapping(value: object) -> object:
    """Recursively redact secrets from a metadata/provenance value before persist.

    Redacts BOTH keys and values: a secret could be smuggled as a dict key."""
    if isinstance(value, dict):
        return {redact_sensitive_text(str(key)): _scrub_mapping(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub_mapping(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value


def approx_tokens(text: str) -> int:
    """Token estimate. Mirrors ``RetrievalEngine._approx_tokens`` (retrieval.py)
    so context budgeting stays consistent with prompt budgeting."""
    return max(1, math.ceil(len(text) / 4)) if text else 0


# --- Redaction result -------------------------------------------------------


@dataclass(frozen=True)
class ContextRedactionResult:
    """Outcome of redacting a context value before it is stored or shown."""

    redacted_text: str
    findings: int
    redacted: bool
    categories: tuple[str, ...] = ()

    def to_dict(self) -> JsonDict:
        return {
            "findings": self.findings,
            "redacted": self.redacted,
            "categories": list(self.categories),
        }


def redact_context_value(text: object) -> ContextRedactionResult:
    """Redact a value and report how many secrets were removed.

    The placeholder substitution is irreversible (``redact_sensitive_text``
    never echoes the original in any branch)."""
    rendered = str(text or "")
    findings = count_secrets(rendered)
    redacted_text = redact_sensitive_text(rendered)
    categories: tuple[str, ...] = ("secret",) if findings else ()
    return ContextRedactionResult(
        redacted_text=redacted_text,
        findings=findings,
        redacted=findings > 0,
        categories=categories,
    )


# --- The contract -----------------------------------------------------------


@dataclass(frozen=True)
class ContextItem:
    """Typed envelope for one piece of context entering the agent."""

    id: str
    kind: str
    origin: str
    display_name: str
    turn_id: str = ""
    uri: str = ""  # locator: path, url, symbol id...
    path: str = ""  # workspace-relative path when applicable
    mime_type: str = ""
    size_bytes: int = 0
    sha256: str = ""  # content hash (raw content identity)
    trust_level: str = TrustLevel.WORKSPACE.value
    risk_class: str = RiskClass.READ_ONLY.value
    redaction_status: str = RedactionStatus.PENDING.value
    extraction_status: str = ExtractionStatus.PENDING.value
    token_estimate: int = 0
    secrets_found: int = 0
    line_range: tuple[int, int] | None = None
    symbol_range: tuple[int, int] | None = None
    content_ref: str = ""  # ref to a redacted blob, never raw inline
    sanitized_preview: str = ""  # short redacted preview, safe to display
    provenance: JsonDict = field(default_factory=dict)
    metadata: JsonDict = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if not str(self.id).strip():
            raise ValueError("ContextItem requiere id.")
        if not str(self.kind).strip():
            raise ValueError("ContextItem requiere kind.")
        if not str(self.display_name).strip():
            raise ValueError("ContextItem requiere display_name.")

    @property
    def requires_approval(self) -> bool:
        """Credential-guarded sources cannot be used without explicit approval."""
        return self.redaction_status == RedactionStatus.BLOCKED.value

    def to_ref(self) -> ContextItemRef:
        return ContextItemRef(id=self.id, kind=self.kind, display_name=self.display_name, sha256=self.sha256)

    def chip(self) -> JsonDict:
        """Compact view-model for a context chip (type/name/size/redaction/tokens/trust)."""
        return {
            "id": self.id,
            "kind": self.kind,
            "display_name": self.display_name,
            "size_bytes": self.size_bytes,
            "redaction_status": self.redaction_status,
            "token_estimate": self.token_estimate,
            "trust_level": self.trust_level,
            "risk_class": self.risk_class,
            "requires_approval": self.requires_approval,
        }

    def to_dict(self) -> JsonDict:
        return {
            "id": self.id,
            "kind": self.kind,
            "origin": self.origin,
            "display_name": self.display_name,
            "turn_id": self.turn_id,
            "uri": self.uri,
            "path": self.path,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "trust_level": self.trust_level,
            "risk_class": self.risk_class,
            "redaction_status": self.redaction_status,
            "extraction_status": self.extraction_status,
            "token_estimate": self.token_estimate,
            "secrets_found": self.secrets_found,
            "line_range": list(self.line_range) if self.line_range else None,
            "symbol_range": list(self.symbol_range) if self.symbol_range else None,
            "content_ref": self.content_ref,
            "sanitized_preview": self.sanitized_preview,
            "provenance": dict(self.provenance),
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> ContextItem:
        def _range(value: object) -> tuple[int, int] | None:
            if isinstance(value, (list, tuple)) and len(value) == 2:
                return (int(value[0]), int(value[1]))
            return None

        return cls(
            id=str(payload.get("id", "")),
            kind=str(payload.get("kind", ContextKind.TEXT.value)),
            origin=str(payload.get("origin", ContextOrigin.SYSTEM.value)),
            display_name=str(payload.get("display_name", "")),
            turn_id=str(payload.get("turn_id", "")),
            uri=str(payload.get("uri", "")),
            path=str(payload.get("path", "")),
            mime_type=str(payload.get("mime_type", "")),
            size_bytes=int(payload.get("size_bytes", 0) or 0),
            sha256=str(payload.get("sha256", "")),
            trust_level=str(payload.get("trust_level", TrustLevel.WORKSPACE.value)),
            risk_class=str(payload.get("risk_class", RiskClass.READ_ONLY.value)),
            redaction_status=str(payload.get("redaction_status", RedactionStatus.PENDING.value)),
            extraction_status=str(payload.get("extraction_status", ExtractionStatus.PENDING.value)),
            token_estimate=int(payload.get("token_estimate", 0) or 0),
            secrets_found=int(payload.get("secrets_found", 0) or 0),
            line_range=_range(payload.get("line_range")),
            symbol_range=_range(payload.get("symbol_range")),
            content_ref=str(payload.get("content_ref", "")),
            sanitized_preview=str(payload.get("sanitized_preview", "")),
            provenance=dict(payload.get("provenance", {}) or {}),
            metadata=dict(payload.get("metadata", {}) or {}),
            created_at=str(payload.get("created_at", "")) or utc_now(),
        )


@dataclass(frozen=True)
class ContextItemRef:
    """Lightweight reference, safe to store in ``job.artifacts`` (refs only)."""

    id: str
    kind: str
    display_name: str
    sha256: str = ""

    def to_dict(self) -> JsonDict:
        return {
            "id": self.id,
            "kind": self.kind,
            "display_name": self.display_name,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> ContextItemRef:
        return cls(
            id=str(payload.get("id", "")),
            kind=str(payload.get("kind", "")),
            display_name=str(payload.get("display_name", "")),
            sha256=str(payload.get("sha256", "")),
        )


@dataclass(frozen=True)
class ContextSelectionSpec:
    """A requested selection (produced by the @-mention parser, GAP-NEXO-002)."""

    kind: str
    locator: str
    line_range: tuple[int, int] | None = None

    def to_dict(self) -> JsonDict:
        return {
            "kind": self.kind,
            "locator": self.locator,
            "line_range": list(self.line_range) if self.line_range else None,
        }


@dataclass(frozen=True)
class ContextSelection:
    """An ordered set of selection specs before resolution into items."""

    specs: tuple[ContextSelectionSpec, ...] = ()

    def to_dict(self) -> JsonDict:
        return {"specs": [spec.to_dict() for spec in self.specs]}


@dataclass(frozen=True)
class ContextBundle:
    """A resolved collection of context items attached to a turn/mission."""

    bundle_id: str
    items: tuple[ContextItem, ...] = ()
    metadata: JsonDict = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)

    @classmethod
    def create(cls, items: tuple[ContextItem, ...] = (), **metadata: object) -> ContextBundle:
        return cls(bundle_id=new_job_id("ctxb"), items=tuple(items), metadata=dict(metadata))

    def token_total(self) -> int:
        return sum(item.token_estimate for item in self.items)

    def blocked_items(self) -> tuple[ContextItem, ...]:
        return tuple(item for item in self.items if item.requires_approval)

    def refs(self) -> tuple[ContextItemRef, ...]:
        return tuple(item.to_ref() for item in self.items)

    def chips(self) -> list[JsonDict]:
        return [item.chip() for item in self.items]

    def render_context(self, max_chars: int = 0) -> str:
        """Render the bundle's redacted previews into the ``active_context``
        string consumed by the retrieval/prompt layer. Skips blocked items."""
        blocks: list[str] = []
        for item in self.items:
            if item.requires_approval:
                continue
            body = item.sanitized_preview or ""
            header = f"# {item.kind}: {item.display_name}"
            if item.path:
                header += f" ({item.path})"
            blocks.append(f"{header}\n{body}".rstrip())
        rendered = "\n\n".join(blocks)
        if max_chars and len(rendered) > max_chars:
            rendered = rendered[:max_chars] + "\n[contexto truncado]"
        return rendered

    def to_dict(self) -> JsonDict:
        return {
            "bundle_id": self.bundle_id,
            "items": [item.to_dict() for item in self.items],
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "token_total": self.token_total(),
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> ContextBundle:
        raw_items = payload.get("items", []) or []
        items = tuple(ContextItem.from_dict(entry) for entry in raw_items)
        return cls(
            bundle_id=str(payload.get("bundle_id", "")) or new_job_id("ctxb"),
            items=items,
            metadata=dict(payload.get("metadata", {}) or {}),
            created_at=str(payload.get("created_at", "")) or utc_now(),
        )


# --- Budgeting --------------------------------------------------------------


@dataclass(frozen=True)
class ContextBudgeter:
    """Enforce a token/byte budget over a set of items."""

    max_tokens: int = DEFAULT_MAX_BUNDLE_TOKENS
    max_item_bytes: int = DEFAULT_MAX_ITEM_BYTES

    def item_fits_bytes(self, size_bytes: int) -> bool:
        return size_bytes <= self.max_item_bytes

    def fit(self, items: tuple[ContextItem, ...]) -> tuple[tuple[ContextItem, ...], tuple[ContextItem, ...]]:
        """Greedily keep items in order until the token budget is exhausted.

        Returns ``(kept, dropped)``. Blocked items are kept in the bundle (so the
        UI can surface them) but contribute 0 tokens via ``render_context``."""
        kept: list[ContextItem] = []
        dropped: list[ContextItem] = []
        used = 0
        for item in items:
            if item.requires_approval:
                kept.append(item)
                continue
            if used + item.token_estimate <= self.max_tokens:
                kept.append(item)
                used += item.token_estimate
            else:
                dropped.append(item)
        return tuple(kept), tuple(dropped)


# --- Resolution -------------------------------------------------------------


class AttachmentResolver:
    """Turn raw inputs/selections into ``ContextItem``s through the workspace
    fence, redaction and the credential guard.

    ``ctx_manager`` is a ``ProjectContextManager`` (provides ``resolve_path``,
    ``root_path`` and the project fence). It is duck-typed to keep this module
    testable in isolation.
    """

    # Suffixes treated as binary attachments (metadata-only, no extraction yet).
    BINARY_SUFFIXES = {
        ".pdf": ContextKind.PDF,
        ".png": ContextKind.IMAGE,
        ".jpg": ContextKind.IMAGE,
        ".jpeg": ContextKind.IMAGE,
        ".gif": ContextKind.IMAGE,
        ".webp": ContextKind.IMAGE,
        ".bmp": ContextKind.IMAGE,
    }

    def __init__(
        self,
        ctx_manager: ProjectContextManager,
        *,
        budgeter: ContextBudgeter | None = None,
    ) -> None:
        self._ctx = ctx_manager
        self._budgeter = budgeter or ContextBudgeter()

    # -- text / diff (no filesystem) ----------------------------------------

    def resolve_text(
        self,
        text: str,
        *,
        display_name: str = "texto pegado",
        turn_id: str = "",
        origin: str = ContextOrigin.USER_PASTE.value,
        kind: str = ContextKind.TEXT.value,
    ) -> ContextItem:
        rendered = str(text or "")
        result = redact_context_value(rendered)
        preview = result.redacted_text[:PREVIEW_MAX_CHARS]
        return ContextItem(
            id=new_context_id(),
            kind=kind,
            origin=origin,
            display_name=display_name,
            turn_id=turn_id,
            mime_type="text/plain",
            size_bytes=len(rendered.encode("utf-8")),
            sha256=sha256_hex(rendered.encode("utf-8")),
            trust_level=TrustLevel.WORKSPACE.value,
            redaction_status=(RedactionStatus.REDACTED if result.redacted else RedactionStatus.CLEAN).value,
            extraction_status=ExtractionStatus.EXTRACTED.value,
            token_estimate=approx_tokens(result.redacted_text),
            secrets_found=result.findings,
            sanitized_preview=preview,
            provenance={"resolver": "text", "turn_id": turn_id},
        )

    def resolve_diff(
        self,
        diff_text: str,
        *,
        display_name: str = "diff",
        turn_id: str = "",
        origin: str = ContextOrigin.MENTION.value,
    ) -> ContextItem:
        return self.resolve_text(
            diff_text,
            display_name=display_name,
            turn_id=turn_id,
            origin=origin,
            kind=ContextKind.DIFF.value,
        )

    # -- filesystem-backed --------------------------------------------------

    def resolve_file(
        self,
        raw_path: str,
        *,
        turn_id: str = "",
        origin: str = ContextOrigin.MENTION.value,
        line_range: tuple[int, int] | None = None,
        allow_sensitive: bool = False,
    ) -> ContextItem:
        """Resolve a file inside the workspace fence into a ContextItem.

        Raises ``ValueError`` on path traversal (the fence) and
        ``FileNotFoundError`` if the file does not exist. Sensitive sources
        (``.env``/keys) are credential-guarded: blocked unless ``allow_sensitive``.
        """
        target = self._ctx.resolve_path(raw_path)  # fence: raises ValueError outside root
        if not target.is_file():
            raise FileNotFoundError(f"No existe el archivo: {target}")
        relative = target.relative_to(self._ctx.root_path).as_posix()
        size = target.stat().st_size
        mime = mimetypes.guess_type(target.name)[0] or ""
        sensitive = ProjectRiskPolicy.is_sensitive_path(relative)
        suffix = target.suffix.lower()
        base = ContextItem(
            id=new_context_id(),
            kind=ContextKind.FILE.value,
            origin=origin,
            display_name=target.name,
            turn_id=turn_id,
            uri=relative,
            path=relative,
            mime_type=mime,
            size_bytes=size,
            line_range=line_range,
            trust_level=TrustLevel.WORKSPACE.value,
            provenance={"resolver": "file", "turn_id": turn_id, "sensitive": sensitive},
        )

        # Credential guard: never load a sensitive source without explicit opt-in.
        if sensitive and not allow_sensitive:
            return replace(
                base,
                redaction_status=RedactionStatus.BLOCKED.value,
                extraction_status=ExtractionStatus.METADATA_ONLY.value,
                metadata={"blocked_reason": "fuente sensible; requiere aprobacion explicita"},
            )

        # Oversized or binary: metadata-only, no content loaded/persisted.
        if size > self._budgeter.max_item_bytes:
            return replace(
                base,
                extraction_status=ExtractionStatus.METADATA_ONLY.value,
                redaction_status=RedactionStatus.PENDING.value,
                metadata={"skipped_reason": "supera el limite de tamano por item"},
            )
        if suffix in self.BINARY_SUFFIXES:
            return replace(
                base,
                kind=self.BINARY_SUFFIXES[suffix].value,
                extraction_status=ExtractionStatus.UNSUPPORTED.value,
                redaction_status=RedactionStatus.PENDING.value,
                metadata={"note": "adjunto binario: solo metadata (sin extraccion)"},
            )

        # Text-like: read raw for a stable content hash, then redact for storage.
        raw_bytes = target.read_bytes()
        sha = sha256_hex(raw_bytes)
        try:
            raw_text = raw_bytes.decode("utf-8", errors="replace")
        except Exception:  # pragma: no cover - decode never raises with replace
            raw_text = ""
        result = redact_context_value(raw_text)
        return replace(
            base,
            sha256=sha,
            redaction_status=(RedactionStatus.REDACTED if result.redacted else RedactionStatus.CLEAN).value,
            extraction_status=ExtractionStatus.EXTRACTED.value,
            token_estimate=approx_tokens(result.redacted_text),
            secrets_found=result.findings,
            sanitized_preview=result.redacted_text[:PREVIEW_MAX_CHARS],
        )

    def resolve_folder(
        self,
        raw_path: str,
        *,
        turn_id: str = "",
        origin: str = ContextOrigin.MENTION.value,
        max_entries: int = 60,
    ) -> ContextItem:
        """Resolve a folder into a metadata-only listing (budget-safe)."""
        base_path, entries = self._ctx.list_entries(raw_path, max_entries=max_entries)
        relative = base_path.relative_to(self._ctx.root_path).as_posix() if base_path != self._ctx.root_path else "."
        listing = "\n".join(entries)
        return ContextItem(
            id=new_context_id(),
            kind=ContextKind.FOLDER.value,
            origin=origin,
            display_name=base_path.name or relative,
            turn_id=turn_id,
            uri=relative,
            path=relative,
            mime_type="inode/directory",
            size_bytes=len(listing.encode("utf-8")),
            trust_level=TrustLevel.WORKSPACE.value,
            redaction_status=RedactionStatus.CLEAN.value,
            extraction_status=ExtractionStatus.METADATA_ONLY.value,
            token_estimate=approx_tokens(listing),
            sanitized_preview=listing[:PREVIEW_MAX_CHARS],
            metadata={"entry_count": len(entries)},
            provenance={"resolver": "folder", "turn_id": turn_id},
        )

    def resolve_symbol(
        self,
        name: str,
        *,
        path: str = "",
        line_range: tuple[int, int] | None = None,
        turn_id: str = "",
        origin: str = ContextOrigin.MENTION.value,
        preview: str = "",
    ) -> ContextItem:
        """Resolve a (pre-located) symbol into a ContextItem. The actual symbol
        lookup against the Graph Layer/inventory lands in GAP-NEXO-002; this is
        the contract the resolver will populate."""
        result = redact_context_value(preview)
        return ContextItem(
            id=new_context_id(),
            kind=ContextKind.SYMBOL.value,
            origin=origin,
            display_name=name,
            turn_id=turn_id,
            uri=f"{path}::{name}" if path else name,
            path=path,
            symbol_range=line_range,
            mime_type="text/x-python",
            trust_level=TrustLevel.WORKSPACE.value,
            redaction_status=(RedactionStatus.REDACTED if result.redacted else RedactionStatus.CLEAN).value,
            extraction_status=(ExtractionStatus.EXTRACTED if preview else ExtractionStatus.METADATA_ONLY).value,
            token_estimate=approx_tokens(result.redacted_text),
            secrets_found=result.findings,
            sanitized_preview=result.redacted_text[:PREVIEW_MAX_CHARS],
            provenance={"resolver": "symbol", "turn_id": turn_id},
        )


# --- Persistence ------------------------------------------------------------


class ContextItemStore:
    """Append-only JSONL store for context items + redacted blobs.

    Lives under ``<data_dir>/context/`` (git-ignored with the rest of
    ``.chatbot_data``). It only ever persists redacted content: items already
    carry redacted previews, and blobs are redacted before write.
    """

    def __init__(self, data_dir: Path) -> None:
        self._dir = Path(data_dir) / "context"
        self._items_file = self._dir / "items.jsonl"
        self._blobs_dir = self._dir / "blobs"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._blobs_dir.mkdir(parents=True, exist_ok=True)
        # NEXO-AUDIT-011: serializa lecturas/escrituras del JSONL y usa escritura
        # atomica + fsync, igual que JsonlStore, para no corromper el archivo ante
        # appends/deletes concurrentes o un crash a mitad de reescritura. El lock es
        # por RUTA (compartido entre instancias que apunten al mismo items.jsonl).
        self._lock = _jsonl_lock_for(self._items_file)

    def _read_all(self) -> list[ContextItem]:
        import json

        with self._lock:
            if not self._items_file.exists():
                return []
            raw = self._items_file.read_text(encoding="utf-8")
        items: list[ContextItem] = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                items.append(ContextItem.from_dict(json.loads(line)))
            except (ValueError, KeyError):  # pragma: no cover - skip corrupt rows
                continue
        return items

    def put_blob(self, sha256: str, text: str) -> str:
        """Store a redacted blob keyed by content hash. Returns the content ref.

        The name is validated as a hex hash so it can never escape blobs/."""
        safe = redact_sensitive_text(str(text or ""))
        name = _safe_blob_name(sha256)
        atomic_write_text(self._blobs_dir / name, safe)
        return f"blobs/{name}"

    def get_blob(self, content_ref: str) -> str:
        raw = str(content_ref).split("/", 1)[-1]
        if not _BLOB_NAME_RE.match(raw):  # never read outside blobs/
            return ""
        blob_path = self._blobs_dir / raw
        if not blob_path.exists():
            return ""
        return blob_path.read_text(encoding="utf-8")

    def append(self, item: ContextItem, *, project_id: str = "") -> ContextItem:
        """Persist an item, re-redacting EVERY free-text field so a raw secret can
        never reach disk even if a caller built the item by hand. Structural fields
        (id/sha256/content_ref/path/kind) are preserved as valid lookup keys."""
        import json

        # El lookup es por `id` (estructural, preservado), asi que redactar un
        # `path`/`uri` token-like no rompe la busqueda pero evita el leak.
        provenance = _scrub_mapping(item.provenance)
        if isinstance(provenance, dict) and re.fullmatch(r"(?:[a-f0-9]{24}|[a-f0-9]{32})", project_id):
            provenance["project_id"] = project_id
        safe = replace(
            item,
            display_name=redact_sensitive_text(item.display_name),
            uri=redact_sensitive_text(item.uri),
            path=redact_sensitive_text(item.path),
            sanitized_preview=redact_sensitive_text(item.sanitized_preview),
            metadata=_scrub_mapping(item.metadata),
            provenance=provenance,
        )
        line = json.dumps(safe.to_dict(), ensure_ascii=False) + "\n"
        with self._lock:
            with self._items_file.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
        return safe

    def list(self) -> list[ContextItem]:
        return self._read_all()

    def get(self, item_id: str) -> ContextItem | None:
        for item in self._read_all():
            if item.id == item_id:
                return item
        return None

    def delete(self, item_id: str) -> bool:
        import json

        with self._lock:
            items = self._read_all()
            remaining = [item for item in items if item.id != item_id]
            if len(remaining) == len(items):
                return False
            lines = [json.dumps(item.to_dict(), ensure_ascii=False) for item in remaining]
            atomic_write_text(self._items_file, "\n".join(lines) + ("\n" if lines else ""))
        return True
