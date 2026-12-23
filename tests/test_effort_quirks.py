from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from nexo.llm_providers.base import ModelRequest, NonFallbackProviderError
from nexo.llm_providers.effort_quirks import (
    ollama_effort_payload,
    openai_compatible_effort_payload,
    provider_effort_capabilities,
)
from nexo.llm_providers.ollama_provider import _ollama_payload_parts
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
from nexo.ollama_client import ChatResult

FLAT = ("openai", "xai", "deepseek", "moonshot", "minimax", "gemini")
SIN_PARAMETRO = ("openai_compatible", "openai_compatible_cloud", "lmstudio", "jan", "llamacpp", "otro")


def _peticion(**extra):
    base = {"alias": "cloud_fallback", "messages": [{"role": "user", "content": "hola"}], "model": "m"}
    base.update(extra)
    return ModelRequest(**base)


def test_proveedores_flat_envian_reasoning_effort_por_nivel() -> None:
    for provider in FLAT:
        for nivel in ("low", "medium", "high"):
            assert openai_compatible_effort_payload(provider, nivel) == {"reasoning_effort": nivel}


def test_nivel_no_declarado_es_fail_closed_sin_egreso() -> None:
    # Ninguno de los flat declara xhigh; openrouter si.
    for provider in FLAT:
        with pytest.raises(NonFallbackProviderError) as ctx:
            openai_compatible_effort_payload(provider, "xhigh")
        assert "No se envio el parametro nativo ni se hizo egreso" in str(ctx.value)
    assert openai_compatible_effort_payload("openrouter", "xhigh") == {"reasoning": {"effort": "xhigh"}}


def test_openrouter_usa_parametro_anidado() -> None:
    assert openai_compatible_effort_payload("openrouter", "low") == {"reasoning": {"effort": "low"}}
    assert openai_compatible_effort_payload("openrouter", "high") == {"reasoning": {"effort": "high"}}


def test_zai_y_qwen_son_binarios_y_none_apaga() -> None:
    assert openai_compatible_effort_payload("zai", "high") == {"thinking": {"type": "enabled"}}
    assert openai_compatible_effort_payload("zai", "low") == {"thinking": {"type": "disabled"}}
    assert openai_compatible_effort_payload("zai", "none") == {"thinking": {"type": "disabled"}}
    assert openai_compatible_effort_payload("qwen", "medium") == {"enable_thinking": True}
    assert openai_compatible_effort_payload("qwen", "none") == {"enable_thinking": False}
    assert openai_compatible_effort_payload("qwen", "") is None


def test_sin_effort_no_viaja_ningun_parametro() -> None:
    for provider in (*FLAT, "openrouter", "zai", "qwen", *SIN_PARAMETRO):
        assert openai_compatible_effort_payload(provider, "") is None
        # none queda como presupuesto interno salvo formas con apagado explicito.
        resultado = openai_compatible_effort_payload(provider, "none")
        if provider in {"zai", "qwen"}:
            assert resultado is not None
        else:
            assert resultado is None


def test_proveedores_sin_entrada_en_la_tabla_nunca_reciben_parametro() -> None:
    for provider in SIN_PARAMETRO:
        for nivel in ("low", "medium", "high", "xhigh", "none"):
            assert openai_compatible_effort_payload(provider, nivel) is None, provider


def test_capacidades_declaran_niveles_por_proveedor() -> None:
    assert provider_effort_capabilities("openai") == ("effort:high", "effort:low", "effort:medium")
    assert provider_effort_capabilities("openrouter") == (
        "effort:high",
        "effort:low",
        "effort:medium",
        "effort:xhigh",
    )
    assert provider_effort_capabilities("zai") == ("effort:low", "effort:medium", "effort:high", "effort:xhigh")
    for provider in SIN_PARAMETRO:
        assert provider_effort_capabilities(provider) == ()


def test_ollama_traduce_a_think_y_rechaza_xhigh() -> None:
    assert ollama_effort_payload("low") == {"think": "low"}
    assert ollama_effort_payload("medium") == {"think": "medium"}
    assert ollama_effort_payload("high") == {"think": "high"}
    assert ollama_effort_payload("none") == {"think": False}
    assert ollama_effort_payload("") is None
    with pytest.raises(NonFallbackProviderError):
        ollama_effort_payload("xhigh")


def test_generate_envia_reasoning_effort_del_proveedor_nombrado() -> None:
    provider = OpenAICompatibleProvider(
        alias="deepseek",
        model="deepseek-chat",
        base_url="https://api.deepseek.com",
        api_key_env="DEEPSEEK_API_KEY",
        provider_name="deepseek",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.return_value = ChatResult(content="ok")

    provider.generate(_peticion(reasoning_effort="high"))

    extra_payload = provider.client.chat_detailed.call_args.kwargs["extra_payload"]
    assert extra_payload["reasoning_effort"] == "high"


def test_generate_generico_no_envia_parametro_de_razonamiento() -> None:
    provider = OpenAICompatibleProvider(
        alias="local",
        model="m",
        base_url="http://127.0.0.1:1234/v1",
        require_api_key=False,
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.return_value = ChatResult(content="ok")

    provider.generate(_peticion(reasoning_effort="high"))

    extra_payload = provider.client.chat_detailed.call_args.kwargs["extra_payload"] or {}
    assert not any(key in extra_payload for key in ("reasoning_effort", "reasoning", "thinking", "enable_thinking"))


def test_generate_extra_payload_explicito_gana_al_quirk() -> None:
    provider = OpenAICompatibleProvider(
        alias="zai",
        model="glm-4.6",
        base_url="https://api.z.ai/api/paas/v4",
        api_key_env="ZAI_API_KEY",
        provider_name="zai",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.return_value = ChatResult(content="ok")

    provider.generate(
        _peticion(
            reasoning_effort="high",
            extra_payload={"thinking": {"type": "disabled"}},
        )
    )

    extra_payload = provider.client.chat_detailed.call_args.kwargs["extra_payload"]
    assert extra_payload["thinking"] == {"type": "disabled"}


def test_generate_nivel_no_declarado_falla_antes_de_llamar_al_cliente() -> None:
    provider = OpenAICompatibleProvider(
        alias="grok",
        model="grok-3-mini",
        base_url="https://api.x.ai/v1",
        api_key_env="XAI_API_KEY",
        provider_name="xai",
    )
    provider.client = MagicMock()

    with pytest.raises(NonFallbackProviderError):
        provider.generate(_peticion(reasoning_effort="xhigh"))

    provider.client.chat_detailed.assert_not_called()


def test_ollama_payload_parts_incluye_think_y_respeta_el_explicito() -> None:
    _, extra = _ollama_payload_parts(_peticion(reasoning_effort="high"))
    assert extra["think"] == "high"
    _, extra = _ollama_payload_parts(_peticion(reasoning_effort="none"))
    assert extra["think"] is False
    _, extra = _ollama_payload_parts(_peticion())
    assert "think" not in extra
    _, extra = _ollama_payload_parts(_peticion(reasoning_effort="low", extra_payload={"think": "high"}))
    assert extra["think"] == "high"


@pytest.mark.parametrize("effort,expected", [("low", "low"), ("high", "high"), ("none", False)])
def test_public_caller_and_factory_deliver_effort_to_ollama(tmp_path, monkeypatch, effort, expected) -> None:
    from nexo.activity import ActivityLogger
    from nexo.config import Settings
    from nexo.contracts import ReasoningEffort
    from nexo.llm_providers.factory import ProviderRegistry
    from nexo.model_caller import ModelCaller
    from nexo.models import ModelRegistry
    from nexo.ollama_client import OllamaClient

    settings = Settings(workspace_path=tmp_path)
    registry = ModelRegistry.from_payload(
        {
            "model_selection": {"mode": "manual", "default_backend": "local_default"},
            "local_default": {"provider": "ollama", "model": "m"},
            "local_fast": {"provider": "ollama", "model": "m"},
            "cloud_fallback": {"provider": "none", "model": ""},
        },
        fallback_model="m",
    )
    client = OllamaClient(base_url="http://127.0.0.1:11434", model="m")
    monkeypatch.setattr(OllamaClient, "list_models", lambda *_a, **_kw: ("m",))
    response = MagicMock(status_code=200)
    response.json.return_value = {"message": {"content": "ok"}, "done": True}
    post = MagicMock(return_value=response)
    monkeypatch.setattr("nexo.ollama_client.requests.post", post)
    caller = ModelCaller(
        client=client,
        settings=settings,
        model_registry=registry,
        providers=ProviderRegistry.from_settings(settings, registry, ollama_client=client),
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
    )

    result = caller.call_model(
        [{"role": "user", "content": "hola"}],
        "local_default",
        reasoning_effort=ReasoningEffort(effort),
    )

    assert result.response == "ok"
    assert post.call_count == 1
    assert post.call_args.kwargs["json"]["think"] == expected
