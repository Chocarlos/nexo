"""``nexo status`` consulta el runtime de la conversacion de run/ui (NEXO-sv7.4, PJM#0256).

Antes status abria el runtime POR PROYECTO del directorio actual mientras run/ui usaban la
conversacion ``cli-default``: la misma carpeta tenia 1 job visible en la conversacion y 0
en status. Aqui se usan engines reales con datos aislados (sin modelo ni red).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import nexo.engine_creation
from nexo.cli_status import status_identity
from nexo.config import Settings
from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScopeStore
from nexo.core import ChatbotEngine


@pytest.fixture
def isolated(tmp_path):
    """Datos de conversaciones y workspace del proyecto en tmp: nada toca el repo ni el perfil real."""
    workspace = tmp_path / "proyecto"
    workspace.mkdir()

    def _settings(**overrides):
        return Settings(**{"workspace_path": workspace, **overrides})

    with patch.object(nexo.engine_creation, "Settings", _settings):
        yield SimpleNamespace(data_root=tmp_path / "datos", workspace=workspace)


def _conversation_engine(data_root: Path, conversation_id: str) -> ChatbotEngine:
    return ChatbotEngine.create_for_conversation(
        conversation_id=conversation_id,
        data_root=data_root,
        resume_jobs=False,
    )


def _queue_jobs(engine: ChatbotEngine, count: int) -> None:
    for index in range(count):
        engine.agent_runtime.create_job(kind="task", objective=f"trabajo {index}", input_query=f"trabajo {index}")


def _jobs(engine: ChatbotEngine) -> int:
    return len(engine.agent_runtime.list_jobs())


def test_status_ve_los_jobs_de_la_conversacion_de_run_ui(isolated) -> None:
    conversation = _conversation_engine(isolated.data_root, CLI_CONVERSATION_ID)
    _queue_jobs(conversation, 1)
    assert _jobs(conversation) == 1

    status_engine = ChatbotEngine.create_readonly(data_root=isolated.data_root)

    assert _jobs(status_engine) == 1
    assert status_identity(status_engine)["conversation_id"] == CLI_CONVERSATION_ID
    # Reproduce el defecto original: el runtime POR PROYECTO no ve el job de la conversacion.
    project_engine = ChatbotEngine.create_readonly(conversation_id=None)
    assert _jobs(project_engine) == 0


def test_status_de_conversaciones_distintas_no_mezcla_jobs(isolated) -> None:
    _queue_jobs(_conversation_engine(isolated.data_root, CLI_CONVERSATION_ID), 1)
    _queue_jobs(_conversation_engine(isolated.data_root, "otra"), 2)

    default = ChatbotEngine.create_readonly(data_root=isolated.data_root)
    other = ChatbotEngine.create_readonly(conversation_id="otra", data_root=isolated.data_root)

    assert _jobs(default) == 1
    assert _jobs(other) == 2
    assert status_identity(other)["conversation_id"] == "otra"


def test_status_sin_conversacion_no_la_crea_y_cae_al_runtime_del_proyecto(isolated) -> None:
    engine = ChatbotEngine.create_readonly(data_root=isolated.data_root)

    assert status_identity(engine)["conversation_id"] is None
    assert not ConversationScopeStore(isolated.data_root).scope_file(CLI_CONVERSATION_ID).exists()


def test_status_con_scope_ilegible_cae_al_runtime_del_proyecto_sin_romper(isolated) -> None:
    store = ConversationScopeStore(isolated.data_root)
    store.create(CLI_CONVERSATION_ID)
    store.scope_file(CLI_CONVERSATION_ID).write_text("{no es json", encoding="utf-8")

    engine = ChatbotEngine.create_readonly(data_root=isolated.data_root)

    assert status_identity(engine)["conversation_id"] is None


def test_create_readonly_de_conversacion_no_reanuda_ni_refresca_el_inventario(isolated) -> None:
    ConversationScopeStore(isolated.data_root).create(CLI_CONVERSATION_ID)

    with patch.object(ChatbotEngine, "_create_for_conversation_scope", return_value="engine") as factory:
        result = ChatbotEngine.create_readonly(data_root=isolated.data_root)

    assert result == "engine"
    assert factory.call_args.kwargs == {"resume_jobs": False, "refresh_inventory": False}
