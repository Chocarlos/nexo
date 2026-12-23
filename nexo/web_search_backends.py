"""Buscadores enchufables para ``web_search`` (bloque 3c): SearXNG o Brave Search API.

``web_search`` no abre la consulta como si fuera una URL (pjm #0235) ni raspa el HTML
de ningun buscador: habla JSON con un backend que el usuario configura.

- ``searxng``: instancia propia (``web_search_url``); necesita ``search.formats: [json]``.
- ``brave``: Brave Search API; la clave ``BRAVE_SEARCH_API_KEY`` sale del entorno o de
  ``CredentialStore`` (keyring/DPAPI), nunca de un archivo de configuracion.
- ``none`` (por defecto): ``web_search`` responde que no hay buscador.

Los resultados siguen siendo contenido externo no confiable: el llamador los envuelve
con ``web_content.wrap_untrusted`` antes de dar nada al modelo.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from nexo.egress_policy import is_privacy_strict
from nexo.http_pinning import (
    PINNED_TARGETS,
    NoRedirectHandler,
    PinnedHTTPHandler,
    PinnedHTTPSHandler,
    resolve_target_addresses,
)
from nexo.models import _is_local_base_url

SEARCH_BACKENDS = ("none", "searxng", "brave")
BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
BRAVE_KEY_NAME = "BRAVE_SEARCH_API_KEY"
DEFAULT_LIMIT = 5
MAX_LIMIT = 10
MAX_QUERY_CHARS = 300
_MAX_TITLE_CHARS = 160
_MAX_SNIPPET_CHARS = 300
_MAX_RESPONSE_BYTES = 1_000_000
_TAG_RE = re.compile(r"<[^>]+>")

HttpGet = Callable[[str, Mapping[str, str]], str]


class SearchBackendError(RuntimeError):
    """Fallo del buscador con un motivo corto y sin secretos."""


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    snippet: str = ""


class SearchBackend(Protocol):
    name: str

    def search(self, query: str, limit: int) -> list[SearchHit]: ...


_SEARCH_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    PinnedHTTPHandler(),
    PinnedHTTPSHandler(),
    NoRedirectHandler(),
)


def http_get_json(url: str, headers: Mapping[str, str], *, timeout: float = 15.0) -> str:
    """GET con cabeceras propias; sin proxies de entorno ni redirects y con IP fijada."""
    if is_privacy_strict():
        raise SearchBackendError("privacy_strict")
    try:
        allow_loopback = _is_local_base_url(url)
    except ValueError:
        allow_loopback = False
    try:
        host, _port, infos = resolve_target_addresses(url, allow_loopback=allow_loopback)
    except RuntimeError as exc:
        raise SearchBackendError(str(exc)) from exc
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    PINNED_TARGETS[request] = (host, infos)
    try:
        with _SEARCH_OPENER.open(request, timeout=timeout) as response:
            return response.read(_MAX_RESPONSE_BYTES).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise SearchBackendError(f"http_{exc.code}") from exc
    except urllib.error.URLError as exc:
        raise SearchBackendError(type(exc.reason).__name__) from exc
    except (OSError, RuntimeError) as exc:
        raise SearchBackendError(type(exc).__name__) from exc


def _clean(text: object, limit: int) -> str:
    return " ".join(_TAG_RE.sub(" ", str(text or "")).split())[:limit]


def _http_url(value: object) -> str:
    candidate = str(value or "").strip()
    parts = urllib.parse.urlsplit(candidate)
    if parts.scheme not in {"http", "https"} or not parts.netloc or any(ord(char) < 33 for char in candidate):
        return ""
    return candidate


def _load_results(body: str, *path: str) -> list[object]:
    try:
        node: object = json.loads(body)
    except ValueError as exc:
        raise SearchBackendError("respuesta_no_json") from exc
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    return node if isinstance(node, list) else []


def _hits(items: list[object], url_key: str, text_key: str, limit: int) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = _http_url(item.get(url_key))
        if not url:
            continue
        hits.append(
            SearchHit(
                title=_clean(item.get("title"), _MAX_TITLE_CHARS) or url,
                url=url,
                snippet=_clean(item.get(text_key), _MAX_SNIPPET_CHARS),
            )
        )
        if len(hits) >= limit:
            break
    return hits


class SearxngBackend:
    name = "searxng"

    def __init__(self, base_url: str, http_get: HttpGet = http_get_json) -> None:
        parts = urllib.parse.urlsplit(str(base_url or "").strip())
        if parts.scheme not in {"http", "https"} or not parts.netloc or parts.username or parts.password:
            raise ValueError("web_search_url debe ser http(s) sin credenciales")
        self._base = f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
        self._http_get = http_get

    def search(self, query: str, limit: int) -> list[SearchHit]:
        url = f"{self._base}/search?{urllib.parse.urlencode({'q': query, 'format': 'json'})}"
        try:
            body = self._http_get(url, {"Accept": "application/json", "User-Agent": "nexo-local-first"})
        except SearchBackendError as exc:
            if str(exc) in {"http_403", "http_401"}:
                raise SearchBackendError("http_403: activa 'json' en search.formats de SearXNG") from exc
            raise
        return _hits(_load_results(body, "results"), "url", "content", limit)


class BraveBackend:
    name = "brave"

    def __init__(self, api_key: str, http_get: HttpGet = http_get_json) -> None:
        if not api_key:
            raise ValueError("falta la clave de Brave Search")
        self._key = api_key
        self._http_get = http_get

    def search(self, query: str, limit: int) -> list[SearchHit]:
        url = f"{BRAVE_ENDPOINT}?{urllib.parse.urlencode({'q': query, 'count': limit})}"
        headers = {"Accept": "application/json", "X-Subscription-Token": self._key, "User-Agent": "nexo-local-first"}
        body = self._http_get(url, headers)
        return _hits(_load_results(body, "web", "results"), "url", "description", limit)


def brave_api_key() -> str:
    """Clave de Brave: entorno primero (como el resto de proveedores), luego el almacen cifrado."""
    from_env = os.environ.get(BRAVE_KEY_NAME, "").strip()
    if from_env:
        return from_env
    try:
        from nexo.credentials import CredentialStore

        return CredentialStore().get(BRAVE_KEY_NAME)
    except Exception:  # noqa: BLE001 - sin almacen usable es lo mismo que sin clave
        return ""


def resolve_search_backend(
    kind: str,
    url: str = "",
    *,
    http_get: HttpGet | None = None,
    api_key: str | None = None,
) -> tuple[SearchBackend | None, str]:
    """``(backend, motivo)``: backend listo, o ``None`` con el motivo de que falte configurar."""
    if is_privacy_strict():
        return None, "buscador bloqueado por privacy_strict"
    selected = str(kind or "none").strip().lower()
    getter = http_get or http_get_json
    if selected == "searxng":
        try:
            return SearxngBackend(url, getter), ""
        except ValueError as exc:
            return None, f"searxng: {exc}"
    if selected == "brave":
        key = brave_api_key() if api_key is None else api_key
        if not key:
            return None, f"brave: falta la clave {BRAVE_KEY_NAME} (entorno o /keys set {BRAVE_KEY_NAME} <clave>)"
        return BraveBackend(key, getter), ""
    if selected not in SEARCH_BACKENDS:
        return None, f"web_search_backend desconocido: {selected[:40]} (usa none, searxng o brave)"
    return None, "no hay buscador configurado (web_search_backend=none): configura SearXNG o Brave"


def describe_search_backend(kind: str, url: str = "") -> str:
    """Estado legible del buscador para ``/web``, doctor y beta-check (nunca la clave)."""
    backend, reason = resolve_search_backend(kind, url, api_key=None)
    if backend is None:
        return reason
    return f"{backend.name} ({urllib.parse.urlsplit(url).netloc})" if backend.name == "searxng" else backend.name


def normalize_limit(raw: object) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, value))


def format_hits(query: str, backend: str, hits: list[SearchHit]) -> str:
    """Lista numerada titulo/URL/fragmento; vacia si no hay resultados."""
    if not hits:
        return ""
    lines = [f"Resultados de {backend} para: {' '.join(query.split())[:MAX_QUERY_CHARS]}"]
    for index, hit in enumerate(hits, start=1):
        lines.append(f"{index}. {hit.title}")
        lines.append(f"   {hit.url}")
        if hit.snippet:
            lines.append(f"   {hit.snippet}")
    return "\n".join(lines)
