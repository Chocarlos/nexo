"""Resolve conversation attachment IDs into the existing ContextBundle contract."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, replace
from urllib.parse import unquote

from nexo.attachment_derived import DerivedAttachmentArtifacts
from nexo.attachment_semantics import AttachmentSemanticAnalyzer
from nexo.context_items import (
    PREVIEW_MAX_CHARS,
    ContextBundle,
    ContextItem,
    ContextKind,
    ContextOrigin,
    ExtractionStatus,
    RedactionStatus,
    TrustLevel,
    approx_tokens,
    new_context_id,
    redact_context_value,
)
from nexo.contracts import JsonDict
from nexo.conversation_attachments import AttachmentRef, ConversationAttachmentStore
from nexo.file_extraction import FileExtractionCancelled, FileExtractionRegistry
from nexo.risk_policy import ProjectRiskPolicy, RiskClass

ATTACHMENT_ONLY_INSTRUCTION = "Analiza los archivos adjuntos y presenta los hallazgos relevantes."
DEFAULT_ATTACHMENT_CONTEXT_TOKENS = 3_000
DEFAULT_ATTACHMENT_PREVIEW_CHARS = PREVIEW_MAX_CHARS
ATTACHMENT_TURN_SNAPSHOT_SCHEMA = "nexo.attachment_turn_context"
ATTACHMENT_TURN_SNAPSHOT_VERSION = 1
_SNAPSHOT_ITEM_METADATA_KEYS = frozenset(
    {
        "attachment_id",
        "extractor",
        "degraded",
        "degraded_reason",
        "warnings",
        "extraction",
        "context_budget_exhausted",
        "context_budget_truncated",
    }
)
_SNAPSHOT_EXTRACTION_METADATA_KEYS = frozenset(
    {"name", "size_bytes", "suffix", "pages", "xml_parts", "fidelity", "width", "height", "format", "mode"}
)
_PERCENT_PATH_TOKEN_RE = re.compile(r"%(?:2f|3a|5c)", re.IGNORECASE)
_FILE_SCHEME_RE = re.compile(r"(?<![A-Za-z0-9_])file\s*:", re.IGNORECASE)
_PERCENT_FILE_SCHEME_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:f|%(?:46|66))(?:i|%(?:49|69))(?:l|%(?:4c|6c))(?:e|%(?:45|65))\s*(?::|%3a)",
    re.IGNORECASE,
)
_PERCENT_DRIVE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])%(?:4[1-9a-f]|5[0-9a]|6[1-9a-f]|7[0-9a])(?:%3a|:)(?:%2f|%5c|[\\/])",
    re.IGNORECASE,
)
_HTTP_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/]", re.IGNORECASE)
_BARE_ROOT_PATH_RE = re.compile(r"(?<![A-Za-z0-9.])[\\/](?=$|[\s\"')=])")
_LOCAL_PATH_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?:\\\\[^\\\s]+|//[^/\s]+|\\[^\\\s]+(?:\\[^\s]*)?|/[^/\s]+(?:/[^\s]*)?|~[\\/])",
    re.IGNORECASE,
)
_PERCENT_PATH_REPLACEMENTS = {"%2f": "/", "%3a": ":", "%5c": "\\"}
_MAX_PERCENT_DECODE_ROUNDS = 32


@dataclass(frozen=True)
class AttachmentTurnContext:
    conversation_id: str
    history_user_input: str
    processing_input: str
    attachment_ids: tuple[str, ...]
    attachment_refs: tuple[AttachmentRef, ...]
    context_bundle: ContextBundle
    max_render_chars: int

    def to_snapshot(self) -> AttachmentTurnContextSnapshot:
        return AttachmentTurnContextSnapshot.from_context(self)


@dataclass(frozen=True)
class AttachmentTurnContextSnapshot:
    """Redacted durable seam for root-owned retry/approval persistence."""

    conversation_id: str
    attachment_ids: tuple[str, ...]
    attachment_refs: tuple[AttachmentRef, ...]
    context_bundle: ContextBundle
    max_render_chars: int
    attachment_only: bool

    @classmethod
    def from_context(cls, context: AttachmentTurnContext) -> AttachmentTurnContextSnapshot:
        snapshot = cls(
            conversation_id=context.conversation_id,
            attachment_ids=context.attachment_ids,
            attachment_refs=context.attachment_refs,
            context_bundle=context.context_bundle,
            max_render_chars=context.max_render_chars,
            attachment_only=not bool(context.history_user_input.strip()),
        )
        snapshot._validate()
        return snapshot

    def to_dict(self) -> JsonDict:
        self._validate()
        return {
            "schema": ATTACHMENT_TURN_SNAPSHOT_SCHEMA,
            "schema_version": ATTACHMENT_TURN_SNAPSHOT_VERSION,
            "conversation_id": self.conversation_id,
            "attachment_ids": list(self.attachment_ids),
            "attachment_refs": [ref.to_dict() for ref in self.attachment_refs],
            "context_bundle": self.context_bundle.to_dict(),
            "max_render_chars": self.max_render_chars,
            "attachment_only": self.attachment_only,
        }

    @classmethod
    def from_dict(cls, payload: object) -> AttachmentTurnContextSnapshot:
        if not isinstance(payload, dict) or not all(isinstance(key, str) for key in payload):
            raise ValueError("AttachmentTurnContextSnapshot requiere un objeto JSON")
        expected = {
            "schema",
            "schema_version",
            "conversation_id",
            "attachment_ids",
            "attachment_refs",
            "context_bundle",
            "max_render_chars",
            "attachment_only",
        }
        if set(payload) != expected:
            raise ValueError("AttachmentTurnContextSnapshot tiene campos faltantes o inesperados")
        if payload.get("schema") != ATTACHMENT_TURN_SNAPSHOT_SCHEMA:
            raise ValueError("Schema de AttachmentTurnContextSnapshot invalido")
        if (
            type(payload.get("schema_version")) is not int
            or payload["schema_version"] != ATTACHMENT_TURN_SNAPSHOT_VERSION
        ):
            raise ValueError("Version de AttachmentTurnContextSnapshot no soportada")
        conversation_id = payload.get("conversation_id")
        raw_ids = payload.get("attachment_ids")
        raw_refs = payload.get("attachment_refs")
        raw_bundle = payload.get("context_bundle")
        max_render_chars = payload.get("max_render_chars")
        attachment_only = payload.get("attachment_only")
        if not isinstance(conversation_id, str) or not conversation_id:
            raise ValueError("conversation_id invalido en AttachmentTurnContextSnapshot")
        if not isinstance(raw_ids, list) or not raw_ids or not all(isinstance(item, str) for item in raw_ids):
            raise ValueError("attachment_ids invalidos en AttachmentTurnContextSnapshot")
        attachment_ids = tuple(raw_ids)
        if len(set(attachment_ids)) != len(attachment_ids):
            raise ValueError("attachment_ids duplicados en AttachmentTurnContextSnapshot")
        if not isinstance(raw_refs, list) or len(raw_refs) != len(attachment_ids):
            raise ValueError("attachment_refs invalidas en AttachmentTurnContextSnapshot")
        try:
            refs = tuple(AttachmentRef.from_dict(item) for item in raw_refs)
        except ValueError as exc:
            raise ValueError("attachment_refs corruptas en AttachmentTurnContextSnapshot") from exc
        if not isinstance(raw_bundle, dict) or not all(isinstance(key, str) for key in raw_bundle):
            raise ValueError("context_bundle invalido en AttachmentTurnContextSnapshot")
        bundle_keys = {"bundle_id", "items", "metadata", "created_at", "token_total"}
        if set(raw_bundle) != bundle_keys or not isinstance(raw_bundle.get("items"), list):
            raise ValueError("context_bundle no cumple el contrato estricto de snapshot")
        if not all(isinstance(item, dict) for item in raw_bundle["items"]):
            raise ValueError("items invalidos en AttachmentTurnContextSnapshot")
        _reject_non_finite_json_floats(raw_bundle)
        bundle = ContextBundle.from_dict(raw_bundle)
        if not _strict_json_equal(bundle.to_dict(), raw_bundle):
            raise ValueError("context_bundle contiene coerciones, defaults o tipos no canonicos")
        for raw_item, item in zip(raw_bundle["items"], bundle.items, strict=True):
            if set(raw_item) != set(item.to_dict()):
                raise ValueError("ContextItem de snapshot tiene campos faltantes o inesperados")
        if type(raw_bundle.get("token_total")) is not int or raw_bundle["token_total"] != bundle.token_total():
            raise ValueError("token_total invalido en AttachmentTurnContextSnapshot")
        if type(max_render_chars) is not int or max_render_chars <= 0:
            raise ValueError("max_render_chars invalido en AttachmentTurnContextSnapshot")
        if type(attachment_only) is not bool:
            raise ValueError("attachment_only invalido en AttachmentTurnContextSnapshot")
        snapshot = cls(
            conversation_id=conversation_id,
            attachment_ids=attachment_ids,
            attachment_refs=refs,
            context_bundle=bundle,
            max_render_chars=max_render_chars,
            attachment_only=attachment_only,
        )
        snapshot._validate()
        return snapshot

    def restore(self, *, user_input: str) -> AttachmentTurnContext:
        self._validate()
        if not isinstance(user_input, str):
            raise ValueError("user_input debe ser un string")
        history_input = "" if self.attachment_only else user_input
        processing_input = ATTACHMENT_ONLY_INSTRUCTION if self.attachment_only else user_input
        return AttachmentTurnContext(
            conversation_id=self.conversation_id,
            history_user_input=history_input,
            processing_input=processing_input,
            attachment_ids=self.attachment_ids,
            attachment_refs=self.attachment_refs,
            context_bundle=self.context_bundle,
            max_render_chars=self.max_render_chars,
        )

    def _validate(self) -> None:
        if not self.conversation_id or not self.attachment_ids:
            raise ValueError("AttachmentTurnContextSnapshot incompleto")
        bundle_payload = self.context_bundle.to_dict()
        try:
            canonical_bundle = ContextBundle.from_dict(bundle_payload).to_dict()
        except (TypeError, ValueError) as exc:
            raise ValueError("ContextBundle del snapshot contiene tipos no canonicos") from exc
        if not _strict_json_equal(canonical_bundle, bundle_payload):
            raise ValueError("ContextBundle del snapshot contiene tipos no canonicos")
        if tuple(ref.attachment_id for ref in self.attachment_refs) != self.attachment_ids:
            raise ValueError("attachment_refs no corresponden a attachment_ids")
        if any(ref.conversation_id != self.conversation_id for ref in self.attachment_refs):
            raise ValueError("attachment_refs pertenecen a otra conversacion")
        metadata = self.context_bundle.metadata
        if metadata != {
            "conversation_id": self.conversation_id,
            "attachment_ids": list(self.attachment_ids),
            "source": "conversation_attachments",
        }:
            raise ValueError("ContextBundle no corresponde al snapshot de adjuntos")
        if len(self.context_bundle.items) != len(self.attachment_ids):
            raise ValueError("ContextBundle no conserva un item por attachment_id")
        for ref, item in zip(self.attachment_refs, self.context_bundle.items, strict=True):
            if item.origin != ContextOrigin.USER_ATTACH.value:
                raise ValueError("ContextBundle contiene un origen no autorizado")
            if item.path or item.uri or item.content_ref:
                raise ValueError("Snapshot de adjuntos no puede contener rutas ni content_ref")
            if item.provenance != {
                "resolver": "conversation_attachment",
                "attachment_id": ref.attachment_id,
            }:
                raise ValueError("Provenance de ContextBundle no corresponde al attachment_id")
            if (
                item.display_name != ref.display_name
                or item.mime_type != ref.mime_type
                or item.size_bytes != ref.size_bytes
                or item.sha256 != ref.sha256
                or item.extraction_status != ref.extraction_status
            ):
                raise ValueError("ContextItem no corresponde a su AttachmentRef")
            if item.metadata.get("attachment_id") != ref.attachment_id:
                raise ValueError("Metadata de ContextItem no corresponde al attachment_id")
            if redact_context_value(item.sanitized_preview).redacted_text != item.sanitized_preview:
                raise ValueError("Snapshot de adjuntos contiene un secreto sin redactar")
            if _looks_like_local_path(item.sanitized_preview):
                raise ValueError("Snapshot de adjuntos contiene una ruta en sanitized_preview")
            _validate_snapshot_metadata(item.metadata)
        if type(self.max_render_chars) is not int or self.max_render_chars <= 0:
            raise ValueError("max_render_chars invalido")
        if type(self.attachment_only) is not bool:
            raise ValueError("attachment_only invalido")


def _validate_snapshot_metadata(value: object) -> None:
    """Accept only canonical extraction metadata and reject path-like values."""

    if not isinstance(value, dict) or not all(isinstance(item_key, str) for item_key in value):
        raise ValueError("Snapshot de adjuntos contiene metadata no JSON")
    unexpected = set(value) - _SNAPSHOT_ITEM_METADATA_KEYS
    if unexpected:
        if any("path" in item.casefold() or item.casefold() in {"uri", "file", "filename"} for item in unexpected):
            raise ValueError("Snapshot de adjuntos contiene metadata de ruta")
        raise ValueError("Snapshot de adjuntos contiene metadata no autorizada")
    extraction = value.get("extraction")
    if extraction is not None:
        if not isinstance(extraction, dict) or not all(isinstance(item_key, str) for item_key in extraction):
            raise ValueError("Snapshot de adjuntos contiene metadata de extraccion invalida")
        if set(extraction) - _SNAPSHOT_EXTRACTION_METADATA_KEYS:
            raise ValueError("Snapshot de adjuntos contiene metadata de extraccion no autorizada")
    _validate_snapshot_metadata_value(value)


def _strict_json_equal(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict) and isinstance(right, dict):
        return set(left) == set(right) and all(_strict_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _strict_json_equal(left_item, right_item) for left_item, right_item in zip(left, right, strict=True)
        )
    return bool(left == right)


def _reject_non_finite_json_floats(value: object) -> None:
    if isinstance(value, dict):
        for item in value.values():
            _reject_non_finite_json_floats(item)
        return
    if isinstance(value, list):
        for item in value:
            _reject_non_finite_json_floats(item)
        return
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Snapshot de adjuntos contiene un float JSON no finito")


def _validate_snapshot_metadata_value(value: object, *, key: str = "metadata") -> None:
    normalized_key = key.casefold()
    if isinstance(value, dict):
        for item_key, item_value in value.items():
            _validate_snapshot_metadata_value(item_value, key=item_key)
        return
    if isinstance(value, list):
        for item in value:
            _validate_snapshot_metadata_value(item, key=key)
        return
    if isinstance(value, str):
        if normalized_key == "attachment_id":
            return
        if _looks_like_local_path(value):
            raise ValueError("Snapshot de adjuntos contiene metadata de ruta")
        if redact_context_value(value).redacted_text != value:
            raise ValueError("Snapshot de adjuntos contiene metadata sensible sin redactar")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Snapshot de adjuntos contiene un float JSON no finito")
        return
    if value is not None and not isinstance(value, int | bool):
        raise ValueError("Snapshot de adjuntos contiene metadata no JSON")


def _looks_like_local_path(value: str) -> bool:
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in value):
        return True
    compatible, percent_encoding_stabilized = _decode_percent_encoding(value)
    if not percent_encoding_stabilized:
        # A value nested beyond the work budget may become a local path in a
        # later consumer. Treat it as unsafe instead of persisting ambiguity.
        return True
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in compatible):
        return True
    without_http_urls = _HTTP_URL_RE.sub("", compatible)
    if _PERCENT_FILE_SCHEME_RE.search(without_http_urls) or _PERCENT_DRIVE_PATH_RE.search(without_http_urls):
        return True
    normalized = _PERCENT_PATH_TOKEN_RE.sub(
        lambda match: _PERCENT_PATH_REPLACEMENTS[match.group(0).casefold()],
        without_http_urls,
    )
    return bool(
        _FILE_SCHEME_RE.search(normalized)
        or _DRIVE_PATH_RE.search(normalized)
        or _BARE_ROOT_PATH_RE.search(normalized)
        or _LOCAL_PATH_VALUE_RE.search(normalized)
    )


def _decode_percent_encoding(value: str) -> tuple[str, bool]:
    """Normalize and decode nested percent encoding under a strict work cap."""

    decoded = unicodedata.normalize("NFKC", value)
    for _ in range(_MAX_PERCENT_DECODE_ROUNDS):
        next_value = unquote(decoded)
        if next_value == decoded:
            return decoded, True
        decoded = unicodedata.normalize("NFKC", next_value)
    return decoded, unquote(decoded) == decoded


class AttachmentTurnContextBuilder:
    def __init__(
        self,
        store: ConversationAttachmentStore,
        *,
        extraction_registry: FileExtractionRegistry | None = None,
        max_tokens: int = DEFAULT_ATTACHMENT_CONTEXT_TOKENS,
        max_preview_chars: int = DEFAULT_ATTACHMENT_PREVIEW_CHARS,
        semantic_analyzer: AttachmentSemanticAnalyzer | None = None,
    ) -> None:
        if max_tokens <= 0 or max_preview_chars <= 0:
            raise ValueError("Los presupuestos de adjuntos deben ser positivos")
        self._store = store
        self._extractor = extraction_registry or FileExtractionRegistry()
        self._derived = DerivedAttachmentArtifacts(store, semantic_analyzer)
        self._max_tokens = int(max_tokens)
        self._max_preview_chars = int(max_preview_chars)

    def build(
        self,
        *,
        conversation_id: str,
        attachment_ids: tuple[str, ...] | list[str],
        user_input: str,
    ) -> AttachmentTurnContext:
        if any(not isinstance(item, str) for item in attachment_ids):
            raise ValueError("attachment_ids solo admite strings")
        ordered_ids = tuple(dict.fromkeys(attachment_ids))
        if not ordered_ids:
            raise ValueError("Se requiere al menos un attachment_id")
        refs = tuple(
            self._store.metadata(attachment_id, conversation_id=conversation_id) for attachment_id in ordered_ids
        )
        per_item_token_budget = max(1, self._max_tokens // len(refs))
        per_item_chars = min(self._max_preview_chars, per_item_token_budget * 4)
        items: list[ContextItem] = []
        updated_refs: list[AttachmentRef] = []
        used_tokens = 0
        for ref in refs:
            item = self._context_item_for_ref(ref, max_chars=per_item_chars)
            remaining_tokens = max(0, self._max_tokens - used_tokens)
            if item.token_estimate > remaining_tokens:
                item = _truncate_item(item, remaining_tokens)
            used_tokens += item.token_estimate
            items.append(item)
            updated_refs.append(
                self._store.update_extraction_status(
                    ref.attachment_id,
                    item.extraction_status,
                    conversation_id=conversation_id,
                )
            )
        bundle = ContextBundle.create(
            tuple(items),
            conversation_id=conversation_id,
            attachment_ids=list(ordered_ids),
            source="conversation_attachments",
        )
        history_input = str(user_input or "") if str(user_input or "").strip() else ""
        processing_input = history_input if history_input else ATTACHMENT_ONLY_INSTRUCTION
        return AttachmentTurnContext(
            conversation_id=conversation_id,
            history_user_input=history_input,
            processing_input=processing_input,
            attachment_ids=ordered_ids,
            attachment_refs=tuple(updated_refs),
            context_bundle=bundle,
            max_render_chars=min(self._max_tokens * 4, len(refs) * (per_item_chars + 180)),
        )

    def _context_item_for_ref(self, ref: AttachmentRef, *, max_chars: int) -> ContextItem:
        sensitive_category = _sensitive_category(ref)
        derived_warnings: list[str] = []
        try:
            extraction, cache_warnings = self._derived.cached(ref)
            derived_warnings.extend(cache_warnings)
            if extraction is None:
                with self._store.open_stream(ref.attachment_id, conversation_id=ref.conversation_id) as stream:
                    extraction = self._extractor.extract_stream(
                        stream,
                        display_name=ref.display_name,
                        mime_type=ref.mime_type,
                        size_bytes=ref.size_bytes,
                        max_chars=max_chars,
                        sensitive_category=sensitive_category,
                    )
                extraction, derive_warnings = self._derived.derive(
                    ref, extraction, sensitive_category=sensitive_category
                )
                derived_warnings.extend(derive_warnings)
            status = ExtractionStatus(extraction.extraction_status).value
            rendered = extraction.text
            if extraction.degraded_reason:
                rendered = "\n\n".join(
                    part for part in [rendered, f"Degradacion explicita: {extraction.degraded_reason}"] if part
                )
            redaction = redact_context_value(rendered)
            preview = redaction.redacted_text[:max_chars]
            if len(redaction.redacted_text) > max_chars and status == ExtractionStatus.EXTRACTED.value:
                status = ExtractionStatus.TRUNCATED.value
            metadata = {
                "attachment_id": ref.attachment_id,
                "extractor": extraction.extractor,
                "degraded": extraction.degraded,
                "degraded_reason": redact_context_value(extraction.degraded_reason).redacted_text,
                "warnings": [
                    redact_context_value(item).redacted_text for item in (*extraction.warnings, *derived_warnings)
                ],
                "extraction": _safe_extraction_metadata(extraction.metadata),
            }
        except FileExtractionCancelled:
            raise
        except Exception as exc:
            status = ExtractionStatus.FAILED.value
            preview = f"Extraccion local no disponible ({type(exc).__name__}); solo metadata validada."
            redaction = redact_context_value(preview)
            metadata = {
                "attachment_id": ref.attachment_id,
                "extractor": "metadata",
                "degraded": True,
                "degraded_reason": preview,
            }
        redaction_status = (RedactionStatus.REDACTED if redaction.redacted else RedactionStatus.CLEAN).value
        return ContextItem(
            id=new_context_id(),
            kind=_context_kind(ref),
            origin=ContextOrigin.USER_ATTACH.value,
            display_name=redact_context_value(ref.display_name).redacted_text,
            uri="",
            path="",
            mime_type=ref.mime_type,
            size_bytes=ref.size_bytes,
            sha256=ref.sha256,
            trust_level=TrustLevel.UNTRUSTED.value,
            risk_class=RiskClass.READ_ONLY.value,
            redaction_status=redaction_status,
            extraction_status=status,
            token_estimate=approx_tokens(preview),
            secrets_found=redaction.findings,
            content_ref="",
            sanitized_preview=preview,
            provenance={"resolver": "conversation_attachment", "attachment_id": ref.attachment_id},
            metadata=metadata,
        )


def render_attachment_bundle(bundle: ContextBundle, *, max_chars: int) -> str:
    """Explicit text-only fallback; the engine never invokes it implicitly."""
    blocks: list[str] = []
    for item in bundle.items:
        status = item.extraction_status or ExtractionStatus.PENDING.value
        header = f"# adjunto: {item.display_name} ({item.mime_type}; estado={status})"
        body = item.sanitized_preview or "Sin preview extraido; consulta los metadatos declarados."
        blocks.append(f"{header}\n{body}".rstrip())
    rendered = "\n\n".join(blocks)
    if len(rendered) > max_chars:
        return f"{rendered[:max_chars]}\n[contexto de adjuntos truncado]"
    return rendered


def _truncate_item(item: ContextItem, remaining_tokens: int) -> ContextItem:
    if remaining_tokens <= 0:
        return replace(
            item,
            extraction_status=ExtractionStatus.TRUNCATED.value,
            token_estimate=0,
            sanitized_preview="",
            metadata={**item.metadata, "context_budget_exhausted": True},
        )
    preview = item.sanitized_preview[: remaining_tokens * 4]
    return replace(
        item,
        extraction_status=ExtractionStatus.TRUNCATED.value,
        token_estimate=approx_tokens(preview),
        sanitized_preview=preview,
        metadata={**item.metadata, "context_budget_truncated": True},
    )


def _context_kind(ref: AttachmentRef) -> str:
    if ref.mime_type == "application/pdf" or ref.display_name.casefold().endswith(".pdf"):
        return ContextKind.PDF.value
    if ref.mime_type.startswith("image/"):
        return ContextKind.IMAGE.value
    return ContextKind.FILE.value


def _sensitive_category(ref: AttachmentRef) -> str:
    if not ProjectRiskPolicy.is_sensitive_path(ref.display_name):
        return ""
    if ref.display_name.casefold().startswith(".env"):
        return "environment_secrets"
    return "sensitive_file"


def _safe_extraction_metadata(metadata: dict[str, object]) -> dict[str, object]:
    safe: dict[str, object] = {}
    for key, value in metadata.items():
        normalized_key = str(key).casefold()
        if normalized_key not in _SNAPSHOT_EXTRACTION_METADATA_KEYS:
            continue
        if isinstance(value, str):
            redacted = redact_context_value(value).redacted_text
            if not _looks_like_local_path(redacted):
                safe[normalized_key] = redacted
        elif isinstance(value, float):
            if math.isfinite(value):
                safe[normalized_key] = value
        elif isinstance(value, int | bool) or value is None:
            safe[normalized_key] = value
    return safe
