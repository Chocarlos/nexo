"""La frontera de salida a la nube redacta tambien el historial nativo de herramientas.

Ola 8 C2 anadio resultados de herramienta y llamadas del assistant al historial. La redaccion de
``_outbound_messages_for_profile`` solo cubria texto: un token en la salida de una herramienta o en los
argumentos de una llamada viajaba en claro a un proveedor cloud sin aprobacion de envio sensible.
"""

import json

import pytest

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.llm_providers.base import ModelMessage, ToolCall, ToolResultContent
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_caller import ModelCaller
from nexo.models import ModelProfile, ModelRegistry
from tests.fake_model_providers import FakeOllamaProvider, FakeOpenAICompatibleProvider
from tests.test_model_caller import FakeOllamaClient

# Valor sintetico con forma de token de GitHub; nunca una credencial real.
SECRET = "ghp_abc123ABC456def789GHI012jkl345MNO6"


@pytest.fixture
def caller(tmp_path) -> ModelCaller:
    registry = ModelRegistry(
        local_default=ModelProfile(provider="ollama", model="qa-model"),
        local_fast=ModelProfile(provider="ollama", model="qa-model"),
        cloud_fallback=ModelProfile(
            provider="openai_compatible",
            model="qa-cloud",
            enabled=True,
            base_url="http://127.0.0.1:1/v1",
            api_key_env="NEXO_QA_WIRE_KEY",
        ),
    )
    return ModelCaller(
        client=FakeOllamaClient(("qa-model",)),
        settings=Settings(workspace_path=tmp_path),
        model_registry=registry,
        providers=ProviderRegistry(
            registry,
            {
                "local_default": FakeOllamaProvider(alias="local_default", model="qa-model"),
                "cloud_fallback": FakeOpenAICompatibleProvider(),
            },
        ),
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
    )


def _history(arguments: str) -> list[ModelMessage]:
    return [
        ModelMessage(role="user", content="Revisa el despliegue"),
        ModelMessage(
            role="assistant",
            content="Voy a ejecutar el comando",
            tool_calls=(ToolCall("call_1", "run_command", arguments),),
        ),
        ModelMessage(role="tool", content=(ToolResultContent("call_1", f"salida con token={SECRET}", False),)),
    ]


def test_cloud_wire_redacts_tool_results_and_call_arguments(caller: ModelCaller) -> None:
    profile = caller.model_registry.cloud_fallback
    arguments = json.dumps({"command": f"curl -H 'Authorization: Bearer {SECRET}' https://example.test", "cwd": "src"})

    outbound = caller._outbound_messages_for_profile(_history(arguments), profile)

    assert SECRET not in repr(outbound)
    call = outbound[1].tool_calls[0]
    assert (call.id, call.name) == ("call_1", "run_command")
    parsed = call.parsed_arguments()  # el wire sigue siendo JSON valido
    assert parsed["cwd"] == "src"
    assert str(parsed["command"]).startswith("curl -H")
    result = outbound[2].content[0]
    assert isinstance(result, ToolResultContent)
    assert (result.tool_call_id, result.is_error) == ("call_1", False)


def test_cloud_wire_redacts_non_json_call_arguments_as_text(caller: ModelCaller) -> None:
    outbound = caller._outbound_messages_for_profile(
        _history(f"password={SECRET} no-es-json"), caller.model_registry.cloud_fallback
    )

    assert SECRET not in repr(outbound)


def test_approved_sensitive_egress_sends_the_history_as_approved(caller: ModelCaller) -> None:
    messages = _history(json.dumps({"command": f"echo {SECRET}"}))

    outbound = caller._outbound_messages_for_profile(
        messages, caller.model_registry.cloud_fallback, allow_sensitive_egress=True
    )

    assert list(outbound) == messages


def test_local_profile_keeps_the_native_history_untouched(caller: ModelCaller) -> None:
    messages = _history(json.dumps({"command": f"echo {SECRET}"}))

    outbound = caller._outbound_messages_for_profile(messages, caller.model_registry.local_default)

    assert list(outbound) == messages


def test_cloud_wire_redacts_values_under_secret_named_json_keys(caller: ModelCaller) -> None:
    # Una contrasena corta no tiene forma de token: solo el nombre de la clave la delata.
    arguments = json.dumps(
        {
            "password": "hunter2",
            "api_key": "plain value",
            "headers": {"Authorization": "Bearer-less secret", "accept": "text/plain"},
            "steps": [{"client_secret": "s3cr3t"}, {"path": "src/app.py"}],
            "max_tokens": 128,
        }
    )

    outbound = caller._outbound_messages_for_profile(_history(arguments), caller.model_registry.cloud_fallback)

    assert "hunter2" not in repr(outbound) and "plain value" not in repr(outbound) and "s3cr3t" not in repr(outbound)
    parsed = outbound[1].tool_calls[0].parsed_arguments()
    assert parsed["password"] == "[REDACTED]"
    assert parsed["headers"]["Authorization"] == "[REDACTED]"
    assert parsed["headers"]["accept"] == "text/plain"  # lo que no es secreto se conserva
    assert parsed["steps"][1] == {"path": "src/app.py"}
    assert parsed["max_tokens"] == 128  # numeros y claves que no terminan en un nombre de secreto


def test_approval_preview_inputs_include_tool_arguments_and_results(caller: ModelCaller) -> None:
    from nexo.redaction import count_secrets

    history = _history(json.dumps({"command": f"echo {SECRET}"}))
    text_only = [message.content for message in history if isinstance(message.content, str)]

    fragments = caller._text_fragments(history)
    joined = "\n".join(fragments)

    # La aprobacion cuenta secretos y estima tokens sobre lo que se enviara: tambien argumentos y salidas.
    assert count_secrets(joined) >= 2
    assert "run_command" in joined and "echo" in joined
    assert len(joined) > len("\n".join(text_only))
