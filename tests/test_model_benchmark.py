from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from nexo.llm_providers.base import ModelResponse, ProviderError
from nexo.model_benchmark import (
    BenchmarkAliasResult,
    _benchmark_recommendations,
    _best_alias,
    _looks_like_json,
    _recommended_tasks,
    render_benchmark_summary,
    run_backend_benchmark,
)
from nexo.models import ModelProfile


class _FakeRegistry:
    def __init__(self, profiles: dict[str, ModelProfile]) -> None:
        self._profiles = profiles

    def aliases(self) -> tuple[str, ...]:
        return tuple(self._profiles)

    def resolve(self, alias: str) -> ModelProfile:
        return self._profiles[alias]


class _FakeProviders:
    def __init__(self, providers: dict[str, object], healths: dict[str, object]) -> None:
        self._providers = providers
        self._healths = healths

    def get(self, alias: str):
        return self._providers.get(alias)

    def health_for_alias(self, alias: str):
        return self._healths[alias]


class _FakeProvider:
    def __init__(self, *, response: ModelResponse | None = None, error: Exception | None = None) -> None:
        self._response = response
        self._error = error

    def supports_json_mode(self) -> bool:
        return True

    def generate(self, request):
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


def _profile(provider: str = "ollama", *, enabled: bool = True) -> ModelProfile:
    return ModelProfile(provider=provider, model="m", enabled=enabled, max_output_tokens=256)


# ---------------------------------------------------------------------------
# run_backend_benchmark
# ---------------------------------------------------------------------------


def test_run_backend_benchmark_covers_all_statuses(tmp_path: Path) -> None:
    profiles = {
        "ok": _profile(),
        "off": _profile(enabled=False),
        "down": _profile(),
        "err": _profile(),
    }
    ok_response = ModelResponse(
        provider="ollama",
        alias="ok",
        model="m",
        content='{"summary": "x", "risk": "low"}',
        latency_ms=200,
        output_tokens=50,
    )
    providers = _FakeProviders(
        providers={
            "ok": _FakeProvider(response=ok_response),
            # "off" no tiene provider -> None
            "down": _FakeProvider(response=ok_response),
            "err": _FakeProvider(error=ProviderError("boom")),
        },
        healths={
            "ok": SimpleNamespace(available=True, error=None),
            "off": SimpleNamespace(available=False, error=None),
            "down": SimpleNamespace(available=False, error="healthcheck falló"),
            "err": SimpleNamespace(available=True, error=None),
        },
    )
    registry = _FakeRegistry(profiles)
    output_path = tmp_path / "bench" / "result.json"

    payload = run_backend_benchmark(providers=providers, registry=registry, output_path=output_path)

    assert output_path.exists()
    on_disk = json.loads(output_path.read_text(encoding="utf-8"))
    assert on_disk == payload
    aliases = payload["aliases"]
    assert aliases["ok"]["status"] == "OK"
    assert aliases["ok"]["json_valid_rate"] == 1.0
    assert aliases["off"]["status"] == "OFF"
    assert aliases["off"]["available"] is False
    assert aliases["down"]["status"] == "UNAVAILABLE"
    assert aliases["err"]["status"] == "ERROR"
    assert aliases["err"]["errors"] == ["boom"]
    assert "recommendations" in payload
    assert "generated_at" in payload


def test_run_backend_benchmark_skips_cloud_without_optin(tmp_path: Path) -> None:
    # I4: sin opt-in cloud, NO se contacta el backend cloud (ni generate ni health).
    profiles = {"cloud_fallback": _profile(provider="openai")}
    exploding = _FakeProvider(error=AssertionError("el cloud NO debe contactarse sin opt-in"))
    providers = _FakeProviders(
        providers={"cloud_fallback": exploding}, healths={}
    )  # health vacio: KeyError si se accede
    registry = _FakeRegistry(profiles)

    payload = run_backend_benchmark(
        providers=providers, registry=registry, output_path=tmp_path / "r.json", allow_cloud=False
    )

    assert payload["aliases"]["cloud_fallback"]["status"] == "SKIPPED"
    assert payload["aliases"]["cloud_fallback"]["available"] is False


def test_run_backend_benchmark_provider_none_but_enabled_is_unavailable(tmp_path: Path) -> None:
    registry = _FakeRegistry({"solo": _profile(enabled=True)})
    providers = _FakeProviders(
        providers={},  # provider None
        healths={"solo": SimpleNamespace(available=False, error="sin proveedor")},
    )
    payload = run_backend_benchmark(providers=providers, registry=registry, output_path=tmp_path / "r.json")
    assert payload["aliases"]["solo"]["status"] == "UNAVAILABLE"


# ---------------------------------------------------------------------------
# render_benchmark_summary
# ---------------------------------------------------------------------------


def test_render_benchmark_summary_includes_metrics_and_recommendations() -> None:
    payload = {
        "aliases": {
            "local_fast": {
                "provider": "ollama",
                "status": "OK",
                "first_token_ms": 800,
                "tokens_per_second": 25.0,
                "json_valid_rate": 1.0,
                "errors": [],
            },
            "broken": {
                "provider": "ollama",
                "status": "ERROR",
                "json_valid_rate": 0.0,
                "errors": ["x", "y", "z"],
            },
        },
        "recommendations": {"quick_chat": "local_fast"},
    }
    text = render_benchmark_summary(payload)
    assert "local_fast / ollama:" in text
    assert "First token: 0.8s" in text
    assert "25.0 tok/s" in text
    assert "JSON válido: 100%" in text
    assert "Error: x, y" in text  # solo los 2 primeros
    assert "Recomendación:" in text
    assert "quick_chat: local_fast" in text


def test_render_benchmark_summary_handles_empty_payload() -> None:
    assert render_benchmark_summary({}) == "Benchmark de backends locales"


# ---------------------------------------------------------------------------
# helpers puros
# ---------------------------------------------------------------------------


def test_looks_like_json() -> None:
    assert _looks_like_json('  {"a": 1}  ') is True
    assert _looks_like_json("texto plano") is False
    assert _looks_like_json("{incompleto") is False


def test_recommended_tasks_by_alias_and_provider() -> None:
    assert _recommended_tasks("local_fast", "ollama", 5.0, False) == ("quick_chat", "lookup")
    assert _recommended_tasks("local_cpp", "llamacpp", 5.0, True) == ("long_analysis", "structured_debug")
    assert _recommended_tasks("local_cpp", "llamacpp", 5.0, False) == ("long_analysis",)
    assert _recommended_tasks("x", "ollama", 12.0, True) == ("code_fix", "review")
    assert _recommended_tasks("x", "openai_compatible", 1.0, True) == ("general",)


def test_best_alias_ranking_and_empty() -> None:
    results = {
        "a": BenchmarkAliasResult(alias="a", provider="ollama", available=True, status="OK", json_valid_rate=1.0),
        "b": BenchmarkAliasResult(alias="b", provider="ollama", available=False, status="ERROR"),
    }
    assert _best_alias(results, prefer={"a"}) == "a"
    assert _best_alias({}, prefer=set()) == ""
    # Solo b, no disponible -> sin candidatos.
    assert _best_alias({"b": results["b"]}, prefer=set()) == ""


def test_benchmark_recommendations_drops_empty() -> None:
    results = {
        "local_fast": BenchmarkAliasResult(
            alias="local_fast", provider="ollama", available=True, status="OK", tokens_per_second=20.0
        ),
    }
    recs = _benchmark_recommendations(results)
    assert recs["quick_chat"] == "local_fast"
    # Todas las claves apuntan al único alias disponible.
    assert set(recs) == {"quick_chat", "code_fix", "long_analysis"}


def test_remote_ollama_is_never_contacted_by_local_benchmark(tmp_path):
    profile = ModelProfile(provider="ollama", model="remote", base_url="https://models.example.invalid")
    # No provider ni health: el gate debe actuar antes de tocar cualquiera.
    result = run_backend_benchmark(
        providers=_FakeProviders({}, {}),
        registry=_FakeRegistry({"remote": profile}),
        output_path=tmp_path / "bench.json",
    )
    assert result["aliases"]["remote"]["status"] == "SKIPPED"
