from __future__ import annotations

import hashlib
import inspect
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from nexo.http_pinning import (
    PINNED_TARGETS as _PINNED_TARGETS,
)
from nexo.http_pinning import (
    AddrInfo as _AddrInfo,
)
from nexo.http_pinning import (
    PinnedHTTPHandler as _PinnedHTTPHandler,
)
from nexo.http_pinning import (
    PinnedHTTPSHandler as _PinnedHTTPSHandler,
)
from nexo.http_pinning import (
    resolve_target_addresses,
)
from nexo.network_policy import NetworkPolicy, default_network_policy
from nexo.redaction import redact_sensitive_text
from nexo.storage import JsonlStore
from nexo.web_content import (
    MAX_CONTENT_CHARS,
    FetchResponse,
    RenderedContent,
    UnsupportedContentType,
    render_fetched,
    sanitize_content,
)
from nexo.web_search_backends import (
    DEFAULT_LIMIT,
    MAX_QUERY_CHARS,
    SearchBackend,
    SearchBackendError,
    format_hits,
)

WEB_TOOLS = ("web_search", "web_fetch", "docs_fetch", "package_metadata_lookup")

Fetcher = Callable[..., FetchResponse | str]
Renderer = Callable[..., RenderedContent]

_SAFE_REASON_RE = re.compile(r"^[A-Za-z0-9_ .:-]{1,60}$")
_MIME_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]{0,60}/[a-z0-9][a-z0-9.+-]{0,60}$")
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _source_type(tool: str) -> str:
    if tool == "docs_fetch":
        return "official_docs"
    if tool == "package_metadata_lookup":
        return "package_registry"
    return "arbitrary_web"


@dataclass(frozen=True)
class WebToolResult:
    tool: str
    url: str
    status: str  # ok | blocked | needs_approval | error
    requires_approval: bool
    reason: str
    redacted_summary: str = ""
    source_type: str = ""
    approval_id: str = ""
    content_hash: str = ""
    audit_logged: bool = False
    citations: tuple[str, ...] = ()
    # Lo que ve el modelo: texto limpio, redactado y acotado. NO viaja en to_dict()
    # (auditoria, HTTP): ahi solo va el resumen de 400 caracteres.
    content: str = ""
    title: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def to_dict(self) -> dict[str, object]:
        return {
            "tool": self.tool,
            "url": redact_sensitive_text(self.url, 300),
            "status": self.status,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
            "redacted_summary": self.redacted_summary,
            "source_type": self.source_type,
            "approval_id": self.approval_id,
            "content_hash": self.content_hash,
            "audit_logged": self.audit_logged,
            "citations": [redact_sensitive_text(item, 500) for item in self.citations],
        }


@dataclass(frozen=True)
class WebAuditEntry:
    tool: str
    url: str
    timestamp: str
    purpose: str
    source_type: str
    approval_id: str
    redacted_summary: str
    content_hash: str
    citations: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "tool": self.tool,
            "url": redact_sensitive_text(self.url, 300),
            "timestamp": self.timestamp,
            "purpose": redact_sensitive_text(self.purpose, 300),
            "source_type": self.source_type,
            "approval_id": self.approval_id,
            "redacted_summary": self.redacted_summary,
            "content_hash": self.content_hash,
            "citations": [redact_sensitive_text(item, 500) for item in self.citations],
        }


class WebToolRunner:
    """Responsible, local-first web tools.

    Hard rules enforced here (not optional):
    - network is OFF by default; every call goes through NetworkPolicy;
    - ask/ask_strict require an explicit approval token before egress;
    - privacy_strict blocks all web tools unconditionally;
    - the actual HTTP fetch is an injected ``fetcher`` so tests never touch
      the network; default fetcher refuses (no real network in-process);
    - ``web_search`` goes through an injected ``SearchBackend`` (SearXNG/Brave): the
      query is NEVER opened as a URL;
    - what the model sees is clean text (HTML converted, hidden text dropped),
      redacted and bounded; the untrusted-content shield is applied by the caller;
    - every executed call is redacted and written to an audit log.
    """

    def __init__(
        self,
        *,
        data_dir: Path,
        policy: NetworkPolicy | None = None,
        privacy_strict: bool = False,
        fetcher: Fetcher | None = None,
        search_backend: SearchBackend | None = None,
        search_backend_reason: str = "",
    ) -> None:
        self.policy = policy or default_network_policy()
        self.privacy_strict = privacy_strict
        self._fetcher = fetcher or (_urllib_fetch if _real_web_fetch_enabled() else None)
        self._search_backend = search_backend
        self._search_backend_reason = search_backend_reason
        self._audit = JsonlStore(Path(data_dir) / "web_audit.jsonl")

    def available(self) -> dict[str, object]:
        return {
            "tools": list(WEB_TOOLS),
            "enabled": not self.privacy_strict,
            "privacy_strict": self.privacy_strict,
            "policy": self.policy.to_dict(),
            "real_fetch_enabled": self._fetcher is not None,
            "search_backend": self._search_backend.name if self._search_backend is not None else "none",
        }

    def run(
        self,
        tool: str,
        *,
        url: str = "",
        query: str = "",
        purpose: str = "",
        approved: bool = False,
        approval_id: str = "",
        limit: int = DEFAULT_LIMIT,
        max_fetch_chars: int | None = None,
        renderer: Renderer | None = None,
    ) -> WebToolResult:
        tool = str(tool or "").strip().lower()
        source_type = _source_type(tool)
        if tool not in WEB_TOOLS:
            return _blocked(tool, url, "web tool desconocida", source_type)
        if tool == "docs_fetch" and not url:
            return _blocked(tool, url, "docs_fetch requiere URL oficial citable", source_type)
        if self.privacy_strict:
            return _blocked(tool, url, "privacy_strict: web deshabilitada incondicionalmente", source_type)
        if tool == "web_search":
            query = " ".join(str(query or "").split())[:MAX_QUERY_CHARS]
            if not query:
                return _blocked(tool, "", "web_search requiere una consulta", source_type)
            url = ""  # la consulta nunca se trata como URL (pjm #0235)
        elif not url:
            return _blocked(tool, url, f"{tool} requiere url", source_type)

        decision = self.policy.check(tool, url=url, approved=approved)
        citations = _citations_for(tool, url=url, query=query)
        if tool == "docs_fetch" and not citations:
            return _blocked(tool, url, "docs_fetch requiere URL citable", source_type)
        if not decision.allowed and decision.requires_approval and not approved:
            return WebToolResult(
                tool=tool,
                url=url,
                status="needs_approval",
                requires_approval=True,
                reason=decision.reason,
                source_type=source_type,
            )
        if not decision.allowed:
            return _blocked(tool, url, decision.reason, source_type)
        granted = approval_id or ("auto" if decision.allowed else "")
        if tool == "web_search":
            return self._run_search(query, purpose, granted, source_type, limit)
        return self._run_fetch(tool, url, purpose, granted, source_type, citations, max_fetch_chars, renderer)

    def audit_log(self, limit: int = 50) -> tuple[dict[str, object], ...]:
        return tuple(self._audit.read_all()[-limit:])

    # --- ejecucion ------------------------------------------------------------

    def _run_fetch(
        self,
        tool: str,
        url: str,
        purpose: str,
        approval_id: str,
        source_type: str,
        citations: tuple[str, ...],
        max_fetch_chars: int | None,
        renderer: Renderer | None,
    ) -> WebToolResult:
        if self._fetcher is None:
            return _error(tool, url, "no hay fetcher configurado; sin red real disponible", source_type)
        try:
            raw = self._call_fetcher(url, max_fetch_chars)
        except Exception as exc:  # never leak a stack trace over the boundary
            return _error(tool, url, f"fallo en fetch: {_safe_reason(exc)}", source_type)
        response = raw if isinstance(raw, FetchResponse) else FetchResponse(text=str(raw))
        try:
            rendered = (renderer or render_fetched)(response, url=url)
        except UnsupportedContentType as exc:
            return _error(tool, url, f"tipo de contenido no soportado: {_safe_content_type(str(exc))}", source_type)
        except Exception as exc:  # noqa: BLE001 - un renderizador roto no debe tumbar la tool
            return _error(tool, url, f"no se pudo interpretar el contenido: {type(exc).__name__}", source_type)
        if response.final_url and response.final_url != url:
            citations = (*citations, redact_sensitive_text(response.final_url, 500))
        content_hash = hashlib.sha256(response.text.encode("utf-8", "replace")).hexdigest()[:16]
        return self._finish(
            tool,
            url,
            purpose,
            approval_id,
            source_type,
            citations,
            content=sanitize_content(rendered.text, MAX_CONTENT_CHARS),
            title=rendered.title,
            content_hash=content_hash,
            audit_url=url,
        )

    def _run_search(self, query: str, purpose: str, approval_id: str, source_type: str, limit: int) -> WebToolResult:
        backend = self._search_backend
        if backend is None:
            reason = self._search_backend_reason or "no hay buscador configurado (web_search_backend=none)"
            return _error("web_search", "", reason, source_type)
        try:
            hits = backend.search(query, max(1, int(limit)))
        except SearchBackendError as exc:
            return _error("web_search", "", f"fallo en el buscador {backend.name}: {_safe_reason(exc)}", source_type)
        except Exception as exc:  # noqa: BLE001 - el motivo es solo el tipo, sin cabeceras ni claves
            return _error("web_search", "", f"fallo en el buscador {backend.name}: {type(exc).__name__}", source_type)
        text = format_hits(query, backend.name, hits) or f"Sin resultados de {backend.name} para: {query}"
        citations = tuple(redact_sensitive_text(hit.url, 500) for hit in hits)
        content_hash = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
        return self._finish(
            "web_search",
            "",
            purpose or query,
            approval_id,
            source_type,
            citations,
            content=sanitize_content(text, MAX_CONTENT_CHARS),
            title="",
            content_hash=content_hash,
            audit_url=f"search:{backend.name}",
        )

    def _finish(
        self,
        tool: str,
        url: str,
        purpose: str,
        approval_id: str,
        source_type: str,
        citations: tuple[str, ...],
        *,
        content: str,
        title: str,
        content_hash: str,
        audit_url: str,
    ) -> WebToolResult:
        summary = redact_sensitive_text(content, 1200)[:400]
        entry = WebAuditEntry(
            tool=tool,
            url=audit_url,
            timestamp=_now(),
            purpose=purpose,
            source_type=source_type,
            approval_id=approval_id,
            redacted_summary=summary,
            content_hash=content_hash,
            citations=citations,
        )
        self._audit.append(entry.to_dict())
        return WebToolResult(
            tool=tool,
            url=url,
            status="ok",
            requires_approval=False,
            reason="ejecutado bajo aprobacion y politica de red",
            redacted_summary=summary,
            source_type=source_type,
            approval_id=approval_id,
            content_hash=content_hash,
            audit_logged=True,
            citations=citations,
            content=content,
            title=title,
        )

    def _call_fetcher(self, target: str, max_chars: int | None) -> FetchResponse | str:
        fetcher = self._fetcher
        if fetcher is None:
            raise RuntimeError("sin_fetcher")
        if max_chars is not None and _accepts_max_chars(fetcher):
            return fetcher(target, max_chars=max_chars)
        return fetcher(target)


def _blocked(tool: str, url: str, reason: str, source_type: str) -> WebToolResult:
    return WebToolResult(
        tool=tool, url=url, status="blocked", requires_approval=False, reason=reason, source_type=source_type
    )


def _error(tool: str, url: str, reason: str, source_type: str) -> WebToolResult:
    return WebToolResult(
        tool=tool, url=url, status="error", requires_approval=False, reason=reason, source_type=source_type
    )


def _safe_reason(exc: BaseException) -> str:
    """Motivo corto y sin secretos: el mensaje solo si ya es una etiqueta (``http_404``)."""
    message = str(exc).strip()
    return message if _SAFE_REASON_RE.match(message) else type(exc).__name__


def _safe_content_type(value: str) -> str:
    """El tipo viene de una cabecera no confiable: solo se muestra si tiene forma de tipo MIME."""
    candidate = value.strip().lower()
    return candidate if _MIME_RE.match(candidate) else "desconocido"


def _accepts_max_chars(fetcher: Fetcher) -> bool:
    try:
        parameters = inspect.signature(fetcher).parameters
    except (TypeError, ValueError):
        return False
    return "max_chars" in parameters or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values())


def _real_web_fetch_enabled() -> bool:
    return os.getenv("NEXO_ENABLE_REAL_WEB_FETCH", "").strip().lower() in {"1", "true", "yes", "on"}


def _resolve_public_addresses(url: str) -> tuple[str, int, tuple[_AddrInfo, ...]]:
    """Valida que la URL HTTP/HTTPS sea publica y devuelve ``(host, port, addrinfos)``."""
    return resolve_target_addresses(
        url,
        allow_loopback=False,
        getaddrinfo_fn=socket.getaddrinfo,
        private_suffixes=_PRIVATE_SUFFIXES,
    )


def assert_public_url(url: str) -> None:
    """Rechaza destinos que no son de Internet publica (SSRF): localhost, redes privadas,
    enlace-local (metadatos de nube), CGNAT y reservadas. Comprueba TODAS las direcciones
    a las que resuelve el nombre."""
    _resolve_public_addresses(url)


def _pinned_target_for_request(req: urllib.request.Request) -> tuple[str, tuple[_AddrInfo, ...]]:
    pinned = _PINNED_TARGETS.get(req)
    if pinned is None:
        host, _port, infos = _resolve_public_addresses(req.full_url)
        pinned = (host, infos)
        _PINNED_TARGETS[req] = pinned
    return pinned


def _urllib_fetch(url: str, *, max_chars: int | None = None) -> FetchResponse:
    limit = max_chars if max_chars is not None else int(os.getenv("NEXO_WEB_MAX_CHARS", "200000") or "200000")
    timeout = float(os.getenv("NEXO_WEB_TIMEOUT_SECONDS", "20") or "20")
    host, _port, infos = _resolve_public_addresses(url)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "nexo-local-first/0.1 (+official-docs-gated)",
            "Accept": "text/html,application/xhtml+xml,application/json,text/plain,text/markdown;q=0.9,*/*;q=0.1",
            "Accept-Encoding": "identity",
        },
        method="GET",
    )
    _PINNED_TARGETS[req] = (host, infos)
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _PinnedHTTPHandler(),
            _PinnedHTTPSHandler(),
            _SameOriginRedirectHandler(),
        )
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(limit + 1)
            content_type = resp.headers.get_content_type() or ""
            charset = resp.headers.get_content_charset() or "utf-8"
            final_url = resp.geturl()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"http_{exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(type(exc.reason).__name__) from exc
    try:
        text = raw.decode(charset, "replace")
    except LookupError:
        text = raw.decode("utf-8", "replace")
    return FetchResponse(text=text[:limit], content_type=content_type, final_url=final_url)


# Nombre publico del fetcher real: lo usan las web tools del agente una vez que el permiso de la
# conversacion cubre la tool (NEXO_ENABLE_REAL_WEB_FETCH queda como forzado para pruebas).
fetch_url = _urllib_fetch


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """No permitir que una aprobacion de destino autorice otro origen via redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(resolved_url)
        old_origin = (old.scheme.lower(), (old.hostname or "").lower(), old.port)
        new_origin = (new.scheme.lower(), (new.hostname or "").lower(), new.port)
        if old_origin != new_origin:
            return None
        redirected = super().redirect_request(req, fp, code, msg, headers, resolved_url)
        if redirected is None:
            return None
        host, _port, infos = _resolve_public_addresses(redirected.full_url)
        _PINNED_TARGETS[redirected] = (host, infos)
        return redirected


def _citations_for(tool: str, *, url: str, query: str) -> tuple[str, ...]:
    if url:
        return (redact_sensitive_text(url, 500),)
    if tool == "web_search" and query:
        return (redact_sensitive_text(f"query:{query}", 500),)
    return ()
