"""HTTP routes for context items / attachments (GAP-NEXO-003, sub-batch 3a).

Materializes the ContextItem contract (GAP-NEXO-001) and the @-mention resolver
(GAP-NEXO-002) over the local HTTP API so the Console (CLI/web mission UI) can
register, list and remove context, and attach it to a mission. JSON-only (the
transport rejects non-JSON); binary uploads are deferred. Sensitive sources
(``.env``/secrets) are credential-guarded: never loaded with content via this
endpoint (fail-closed).
"""

from __future__ import annotations

import json
import logging
from urllib.parse import unquote

from nexo.context_items import (
    DEFAULT_MAX_BUNDLE_TOKENS,
    AttachmentResolver,
    ContextBudgeter,
    ContextBundle,
    ContextItemStore,
    ContextKind,
    ContextOrigin,
    ContextSelectionSpec,
    ExtractionStatus,
)
from nexo.context_mentions import ContextMentionResolver
from nexo.contracts import ReasoningEffort
from nexo.http_contracts import MAX_BODY_BYTES
from nexo.job_model_routing import KNOWN_MODEL_ALIASES, effort_to_max_steps

LOGGER = logging.getLogger(__name__)

_SUPPORTED_KINDS = (
    ContextKind.TEXT.value,
    ContextKind.FILE.value,
    ContextKind.FOLDER.value,
    ContextKind.SYMBOL.value,
    ContextKind.DIFF.value,
)
_MAX_TEXT_CHARS = MAX_BODY_BYTES // 2
_PREVIEW_RENDER_CHARS = 8_000


def _context_components(handler):
    """Return (ctx_manager, inventory, store) or None if no workspace is open."""
    registry = None
    getter = getattr(handler, "_tool_registry", None)
    if callable(getter):
        registry = getter()
    registry = registry or getattr(handler, "tool_registry", None)
    ctx = getattr(registry, "project_context", None)
    if ctx is None:
        return None
    inventory = getattr(registry, "inventory", None)
    store = ContextItemStore(ctx.profile.data_dir)
    return ctx, inventory, store


def _capabilities_payload() -> dict:
    return {
        "supported_kinds": list(_SUPPORTED_KINDS),
        "mentions": ["@file:<ruta>", "@folder:<ruta>", "@symbol:<nombre>", "@diff", "@current"],
        "uploads": {
            "supported": False,
            "reason": "transport JSON-only (cap 64KB); subir binarios queda para una iteracion posterior",
        },
        "max_bundle_tokens": DEFAULT_MAX_BUNDLE_TOKENS,
        "max_text_chars": _MAX_TEXT_CHARS,
        "redaction": "los items se redactan antes de persistir; .env/secretos quedan BLOCKED (sin contenido)",
        "endpoints": [
            "GET /context/capabilities",
            "GET /context/items",
            "POST /context/items",
            "POST /context/items/<id>/delete",
        ],
        # Controles seleccionables por mision (GAP-NEXO-014), config-driven.
        "model_aliases": sorted(KNOWN_MODEL_ALIASES),
        "reasoning_efforts": [effort.value for effort in ReasoningEffort],
        "effort_to_max_steps": {effort.value: effort_to_max_steps(effort) for effort in ReasoningEffort},
    }


def dispatch_context_get(handler, parsed) -> bool:
    path = parsed.path
    if path == "/context/capabilities":
        handler._json(200, _capabilities_payload())
        return True
    if path == "/context/items":
        comp = _context_components(handler)
        if comp is None:
            handler._json(409, {"error": "workspace no disponible"})
            return True
        _, _, store = comp
        handler._json(200, {"items": [item.to_dict() for item in store.list()]})
        return True
    return False


def dispatch_context_post(handler, parsed) -> bool:
    path = parsed.path
    if path == "/context/items":
        _create_context_item(handler)
        return True
    if path.startswith("/context/items/") and path.endswith("/delete"):
        _delete_context_item(handler, path)
        return True
    return False


def _create_context_item(handler) -> None:
    comp = _context_components(handler)
    if comp is None:
        handler._json(409, {"error": "workspace no disponible"})
        return
    ctx, inventory, store = comp
    try:
        body = handler._read_body()
        kind = str(body.get("kind", "")).strip().lower()
        if kind not in _SUPPORTED_KINDS:
            raise ValueError(f"kind no soportado: {kind!r}")
        resolver = AttachmentResolver(ctx)
        if kind == ContextKind.TEXT.value:
            text = str(body.get("text", ""))[:_MAX_TEXT_CHARS]
            item = resolver.resolve_text(
                text,
                display_name=str(body.get("display_name", "texto pegado"))[:200],
                origin=ContextOrigin.USER_PASTE.value,
            )
        else:
            locator = str(body.get("locator", "")).strip()
            if not locator:
                raise ValueError("locator requerido")
            # Credential guard fail-closed: no se expone allow_sensitive por la API;
            # adjuntar fuentes sensibles (.env/secretos) queda BLOCKED sin contenido.
            mention = ContextMentionResolver(ctx, attachment_resolver=resolver, inventory=inventory)
            item = mention.resolve_spec(ContextSelectionSpec(kind=kind, locator=locator))
    except (ValueError, json.JSONDecodeError) as exc:
        handler._json(400, {"error": str(exc)})
        return
    if item.extraction_status == ExtractionStatus.FAILED.value:
        # Rechazo (traversal/inexistente): no se persiste basura.
        handler._json(422, {"error": item.metadata.get("error", "no se pudo resolver"), "item": item.to_dict()})
        return
    stored = store.append(item, project_id=ctx.profile.project_id)
    handler._json(201, stored.to_dict())


def _delete_context_item(handler, path: str) -> None:
    comp = _context_components(handler)
    if comp is None:
        handler._json(409, {"error": "workspace no disponible"})
        return
    _, _, store = comp
    parts = [unquote(item) for item in path.split("/") if item]
    # /context/items/<id>/delete -> ["context", "items", "<id>", "delete"]
    if len(parts) != 4:
        handler._json(404, {"error": "not found"})
        return
    item_id = parts[2]
    deleted = store.delete(item_id)
    handler._json(200 if deleted else 404, {"deleted": deleted, "id": item_id})


def build_mission_context_artifacts(ctx, inventory, store, *, context_item_ids=None, mentions: str = "") -> dict:
    """Transport-agnostic core: resuelve ``context_item_ids`` + ``mentions`` a refs
    + preview redactado para los artifacts del job. Reusable por HTTP y CLI (la
    Console). No depende de un handler HTTP; recibe los componentes directamente.

    Persiste los items resueltos por mention (para que sean listables). Devuelve
    ``{}`` si no hay items (nunca bloquea la creacion de la mision).
    """
    items = []
    if isinstance(context_item_ids, (list, tuple)):
        for raw_id in context_item_ids:
            found = store.get(str(raw_id))
            if found is not None:
                items.append(found)
    mentions = str(mentions or "").strip()
    if mentions:
        resolver = ContextMentionResolver(ctx, inventory=inventory)
        bundle, _ = resolver.resolve(mentions)
        for resolved in bundle.items:
            store.append(resolved)
            items.append(resolved)
    if not items:
        return {}
    # Aplica el presupuesto de tokens al bundle de la mision (NEXO-AUDIT-019): el
    # limite declarado (DEFAULT_MAX_BUNDLE_TOKENS, publicado en capabilities) ahora
    # se respeta de verdad. Greedy en orden hasta agotar el presupuesto; los items
    # que requieren aprobacion se conservan (aportan 0 tokens al render).
    budgeter = ContextBudgeter(max_tokens=DEFAULT_MAX_BUNDLE_TOKENS)
    kept, dropped = budgeter.fit(tuple(items))
    if dropped:
        LOGGER.warning(
            "Context bundle de mision recortado por presupuesto: %d de %d items descartados (limite %d tokens).",
            len(dropped),
            len(items),
            DEFAULT_MAX_BUNDLE_TOKENS,
        )
    bundle = ContextBundle.create(kept, source="mission")
    artifacts: dict = {
        "context_item_ids": [item.id for item in kept],
        "context_preview": bundle.render_context(max_chars=_PREVIEW_RENDER_CHARS),
        "context_token_estimate": bundle.token_total(),
    }
    if dropped:
        # Persistidos/listables, pero fuera del set activo de la mision.
        artifacts["context_items_over_budget"] = [item.id for item in dropped]
    return artifacts


def resolve_mission_context(handler, body: dict) -> dict:
    """Resolve ``context_item_ids`` + ``mentions`` from an HTTP mission body into
    refs + a redacted preview, to be merged into the job artifacts.

    Thin HTTP wrapper over ``build_mission_context_artifacts``. Returns ``{}`` when
    there is no context or no workspace (never blocks mission creation).
    """
    raw_ids = body.get("context_item_ids")
    mentions = str(body.get("mentions", "")).strip()
    if not raw_ids and not mentions:
        return {}
    comp = _context_components(handler)
    if comp is None:
        return {}
    ctx, inventory, store = comp
    return build_mission_context_artifacts(ctx, inventory, store, context_item_ids=raw_ids, mentions=mentions)
