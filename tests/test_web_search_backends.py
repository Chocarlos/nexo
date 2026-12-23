"""Bloque 3c: buscadores SearXNG y Brave con respuestas JSON de ejemplo (sin red)."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from nexo.web_search_backends import (
    BRAVE_KEY_NAME,
    BraveBackend,
    SearchBackendError,
    SearchHit,
    SearxngBackend,
    describe_search_backend,
    format_hits,
    normalize_limit,
    resolve_search_backend,
)

SEARXNG_JSON = json.dumps(
    {
        "results": [
            {
                "title": "asyncio - Python",
                "url": "https://docs.python.org/3/library/asyncio.html",
                "content": "Coroutines <b>and</b> tasks.",
            },
            {"title": "Sin esquema", "url": "javascript:alert(1)", "content": "descartado"},
            {"title": "Otro", "url": "https://example.org/a b", "content": "con espacio, descartado"},
            {"url": "https://example.org/sin-titulo", "content": "usa la URL como titulo"},
            "no-es-un-dict",
            {"title": "Cuarto", "url": "http://example.net/x", "content": "x" * 600},
        ]
    }
)
BRAVE_JSON = json.dumps(
    {
        "web": {
            "results": [
                {"title": "Brave uno", "url": "https://a.example/1", "description": "texto <strong>resaltado</strong>"},
                {"title": "Brave dos", "url": "https://a.example/2", "description": ""},
            ]
        }
    }
)


class _Recorder:
    def __init__(self, body: str = "{}", error: Exception | None = None) -> None:
        self.body = body
        self.error = error
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: dict[str, str]) -> str:
        self.calls.append((url, dict(headers)))
        if self.error is not None:
            raise self.error
        return self.body


# ───────────────────────── SearXNG ─────────────────────────


def test_searxng_pide_json_y_respeta_la_ruta_base() -> None:
    http = _Recorder(SEARXNG_JSON)
    SearxngBackend("https://busca.example/searx/", http).search("python asyncio & más", 5)

    url, headers = http.calls[0]
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == "https://busca.example/searx/search"
    assert parse_qs(parts.query) == {"q": ["python asyncio & más"], "format": ["json"]}
    assert headers["Accept"] == "application/json"


def test_searxng_normaliza_resultados_y_descarta_lo_inseguro() -> None:
    hits = SearxngBackend("http://localhost:8080", _Recorder(SEARXNG_JSON)).search("x", 10)

    assert [hit.url for hit in hits] == [
        "https://docs.python.org/3/library/asyncio.html",
        "https://example.org/sin-titulo",
        "http://example.net/x",
    ]
    assert hits[0].snippet == "Coroutines and tasks."  # etiquetas fuera
    assert hits[1].title == "https://example.org/sin-titulo"
    assert len(hits[2].snippet) == 300


def test_searxng_respeta_el_limite() -> None:
    assert len(SearxngBackend("http://localhost:8080", _Recorder(SEARXNG_JSON)).search("x", 1)) == 1


@pytest.mark.parametrize(
    "base", ["", "ftp://x.example", "file:///etc/passwd", "https://user:pw@x.example", "no-es-url"]
)
def test_searxng_rechaza_urls_base_invalidas(base: str) -> None:
    with pytest.raises(ValueError):
        SearxngBackend(base)


def test_searxng_sin_json_habilitado_explica_que_activar() -> None:
    backend = SearxngBackend("http://localhost:8080", _Recorder(error=SearchBackendError("http_403")))

    with pytest.raises(SearchBackendError, match="search.formats"):
        backend.search("x", 3)


def test_una_respuesta_que_no_es_json_es_un_error_limpio() -> None:
    with pytest.raises(SearchBackendError, match="respuesta_no_json"):
        SearxngBackend("http://localhost:8080", _Recorder("<html>login</html>")).search("x", 3)


def test_una_respuesta_json_con_otra_forma_da_cero_resultados() -> None:
    assert SearxngBackend("http://localhost:8080", _Recorder('{"results": "no"}')).search("x", 3) == []
    assert SearxngBackend("http://localhost:8080", _Recorder("[1, 2]")).search("x", 3) == []


# ───────────────────────── Brave ─────────────────────────


def test_brave_envia_la_clave_solo_en_la_cabecera() -> None:
    http = _Recorder(BRAVE_JSON)
    hits = BraveBackend("brv-secreta-123456", http).search("fastapi", 3)

    url, headers = http.calls[0]
    assert url.startswith("https://api.search.brave.com/res/v1/web/search?")
    assert parse_qs(urlsplit(url).query) == {"q": ["fastapi"], "count": ["3"]}
    assert headers["X-Subscription-Token"] == "brv-secreta-123456"
    assert "brv-secreta" not in url
    assert hits == [
        SearchHit("Brave uno", "https://a.example/1", "texto resaltado"),
        SearchHit("Brave dos", "https://a.example/2", ""),
    ]


def test_brave_sin_clave_no_se_construye() -> None:
    with pytest.raises(ValueError):
        BraveBackend("")


# ───────────────────────── resolucion y descripcion ─────────────────────────


def test_sin_buscador_dice_que_configurar() -> None:
    backend, reason = resolve_search_backend("none")

    assert backend is None
    assert "web_search_backend=none" in reason and "SearXNG" in reason and "Brave" in reason


def test_un_buscador_desconocido_se_explica() -> None:
    backend, reason = resolve_search_backend("bing")

    assert backend is None and "bing" in reason and "searxng" in reason


def test_searxng_configurado_y_mal_configurado() -> None:
    backend, reason = resolve_search_backend("searxng", "https://busca.example")
    assert isinstance(backend, SearxngBackend) and reason == ""

    broken, broken_reason = resolve_search_backend("searxng", "")
    assert broken is None and broken_reason.startswith("searxng:")


def test_brave_toma_la_clave_del_parametro_el_entorno_o_el_almacen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BRAVE_KEY_NAME, raising=False)
    monkeypatch.setattr("nexo.credentials.CredentialStore.get", lambda self, name: "")
    missing, reason = resolve_search_backend("brave")
    assert missing is None and BRAVE_KEY_NAME in reason and "/keys set" in reason

    explicit, _ = resolve_search_backend("brave", api_key="clave-explicita-1")
    assert isinstance(explicit, BraveBackend)

    monkeypatch.setenv(BRAVE_KEY_NAME, "clave-de-entorno-1")
    from_env, _ = resolve_search_backend("brave")
    assert isinstance(from_env, BraveBackend)

    monkeypatch.delenv(BRAVE_KEY_NAME)
    monkeypatch.setattr("nexo.credentials.CredentialStore.get", lambda self, name: "clave-del-almacen-1")
    from_store, _ = resolve_search_backend("brave")
    assert isinstance(from_store, BraveBackend)


def test_describe_nunca_incluye_la_clave(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BRAVE_KEY_NAME, "clave-de-entorno-1")

    assert describe_search_backend("brave") == "brave"
    assert "clave-de-entorno-1" not in describe_search_backend("brave")
    assert describe_search_backend("searxng", "https://busca.example/x") == "searxng (busca.example)"
    assert "no hay buscador" in describe_search_backend("none")


# ───────────────────────── utilidades ─────────────────────────


def test_normalize_limit() -> None:
    assert [normalize_limit(v) for v in (None, "x", 0, -4, 3, "7", 99)] == [5, 5, 1, 1, 3, 7, 10]


def test_format_hits_numera_y_vacio_si_no_hay() -> None:
    text = format_hits(
        "python  asyncio", "searxng", [SearchHit("T1", "https://a.example", "s1"), SearchHit("T2", "https://b.example")]
    )

    assert text == (
        "Resultados de searxng para: python asyncio\n1. T1\n   https://a.example\n   s1\n2. T2\n   https://b.example"
    )
    assert format_hits("x", "searxng", []) == ""
