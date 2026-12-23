from __future__ import annotations

import json
import os
import shutil
import unittest
from contextlib import AbstractContextManager, ExitStack
from json import dumps as json_dumps
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import requests

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.ollama_client import ChatResult


def _http_response(status: int, body: dict[str, object]) -> SimpleNamespace:
    """Respuesta minima de `requests` para el wire de Ollama (estado, cuerpo JSON y cierre)."""
    response = SimpleNamespace(status_code=status, headers={})

    def raise_for_status() -> None:
        if status >= 400:
            raise requests.HTTPError(f"{status} Client Error", response=response)

    response.raise_for_status = raise_for_status
    response.json = lambda: body
    response.text = json.dumps(body)
    response.close = lambda: None
    return response


class AgentIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        # Sin red: con un Ollama local, ModelCaller filtra los candidatos por su inventario real (/api/tags) y estas
        # pruebas dependerian del equipo; un puerto cerrado las deja iguales en cualquier maquina.
        environment = patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://127.0.0.1:9"})
        environment.start()
        self.addCleanup(environment.stop)
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"integration-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "storage.py").write_text(
            "def load_data():\n    return {'ok': True}\n",
            encoding="utf-8",
        )
        (self.root / "nexo" / "settings.py").write_text(
            "def load_settings():\n    return {'env': 'test'}\n",
            encoding="utf-8",
        )
        (self.root / "app.py").write_text(
            "from nexo.storage import load_data\n\ndef main():\n    return load()\n",
            encoding="utf-8",
        )
        self.engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root),
            self.root,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _scripted_client(self) -> AbstractContextManager[object]:
        """Doble del cliente de Ollama: `chat` (texto) y `chat_detailed` (el ciclo de herramientas del turno).

        El turno envia las tools nativas al proveedor y este usa `chat_detailed`; sin doblarlo la llamada saldria
        al Ollama real y el ciclo bloqueado se mostraria como respuesta.
        """
        stack = ExitStack()
        stack.enter_context(patch.object(self.engine.client, "chat", side_effect=self._scripted_chat))
        stack.enter_context(patch.object(self.engine.client, "chat_detailed", side_effect=self._scripted_chat_detailed))
        return stack

    def _scripted_chat_detailed(
        self, messages: list[dict[str, str]], model: str | None = None, **kwargs: object
    ) -> ChatResult:
        return ChatResult(content=self._scripted_chat(messages, model, **kwargs), finish_reason="stop")

    def test_debug_fix_flow_generates_patch_preview_and_persists_state(self) -> None:
        with self._scripted_client():
            response = self.engine.process(
                'Traceback (most recent call last):\n  File "app.py", line 4, in main\n'
                "    return load()\nNameError: name 'load' is not defined"
            )

        self.assertIn("Diagnostico", response)
        self.assertIn("```diff", response)
        self.assertIsNotNone(self.engine.pending_patch)
        self.assertIsNotNone(self.engine.last_task_state)
        self.assertEqual(self.engine.last_task_state.status, "awaiting_patch_confirmation")
        self.assertEqual(self.engine.last_task_state.current_step, "review")
        self.assertEqual(self.engine.pending_patch.paths, ("app.py",))
        self.assertIn("NameError", self.engine.pending_patch.origin_request)
        self.assertTrue(self.engine.project_context.profile.workflow_file.exists())

        reloaded = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)
        self.assertIsNotNone(reloaded.pending_patch)
        self.assertEqual(reloaded.pending_patch.paths, ("app.py",))
        self.assertIn("NameError", reloaded.pending_patch.origin_request)
        self.assertIsNotNone(reloaded.last_task_state)
        self.assertEqual(reloaded.last_task_state.status, "awaiting_patch_confirmation")
        self.assertEqual(reloaded.last_task_state.current_step, "review")

    def test_generate_flow_produces_module_patch_preview(self) -> None:
        with self._scripted_client():
            response = self.engine.process("crea un modulo cache.py similar a nexo/storage.py")

        self.assertIn("cache.py", response)
        self.assertIn("```diff", response)
        self.assertIsNotNone(self.engine.pending_patch)
        self.assertEqual(self.engine.pending_patch.paths, ("cache.py",))

    def test_retrieval_loads_expected_file_and_writes_workflow_trace(self) -> None:
        with self._scripted_client():
            response = self.engine.process("donde se carga la configuracion en settings")

        self.assertIn("nexo/settings.py", response)
        rows = self.engine.workflow_store.read_all()
        self.assertTrue(rows)
        latest = rows[-1]
        self.assertIn("nexo/settings.py", latest.get("selected_paths", []))
        self.assertIn("workflow_nodes", latest)
        self.assertIn("pipeline_task_state", latest)
        self.assertEqual(latest["pipeline_task_state"].get("current_step"), "respond")

    def test_turn_on_a_model_without_native_tools_still_answers(self) -> None:
        """Ollama rechaza `tools` con HTTP 400 en modelos que no las admiten: el turno responde igual, no se bloquea."""
        chat_requests: list[bool] = []

        def post(url: str, json: dict[str, object] | None = None, **kwargs: object) -> SimpleNamespace:
            # El parametro `json` (firma de requests.post) sombrea el modulo: usa el alias.
            payload = json or {}
            if not url.endswith("/api/chat"):
                return _http_response(200, {})
            chat_requests.append(bool(payload.get("tools")))
            if payload.get("tools"):
                error = f"registry.ollama.ai/library/{payload.get('model')} does not support tools"
                return _http_response(400, {"error": error})
            content = "La configuracion se carga en `nexo/settings.py`."
            if payload.get("format") is not None:
                # Ollama con `format` (schema del transporte por texto, NEXO-20t) responde el sobre JSON.
                content = json_dumps({"content": content, "tool_calls": []})
            message = {"role": "assistant", "content": content}
            return _http_response(200, {"message": message, "done": True, "done_reason": "stop"})

        with patch("nexo.ollama_client.requests.post", post):
            response = self.engine.process("donde se carga la configuracion en settings")

        self.assertIn("nexo/settings.py", response)
        self.assertNotIn("bloqueado", response)
        self.assertTrue(chat_requests[0], "el primer intento viaja con las tools nativas")
        self.assertFalse(chat_requests[-1], "tras el 400 la peticion sigue como chat de texto con formato JSON")

    def _scripted_chat(self, messages: list[dict[str, str]], model: str | None = None, **kwargs: object) -> str:
        del model, kwargs
        system_prompt = messages[0]["content"].lower() if messages else ""
        last_user_message = next(
            (message["content"] for message in reversed(messages) if message.get("role") == "user"),
            "",
        )
        active_context = "\n\n".join(message["content"] for message in messages if message.get("role") == "system")
        lowered_user = last_user_message.lower()

        if "modo deep analysis" in system_prompt:
            return "Analisis intermedio: error real detectado; conviene revisar app.py y su import desde nexo.storage."

        if "issues detectados" in lowered_user:
            return self._revision_response(lowered_user)

        if "traceback" in lowered_user or "nameerror" in lowered_user:
            return (
                "Diagnostico: `app.py` llama a `load()` pero el modulo solo expone `load_data()`.\n\n"
                "Archivo y linea: `app.py`, linea 4.\n\n"
                "Causa raiz: el simbolo invocado no coincide con la API real de `nexo/storage.py`.\n\n"
                "Verificacion: reemplazar la llamada y mantener el import actual.\n\n"
                "```python path=app.py\n"
                "from nexo.storage import load_data\n\n"
                "def main():\n"
                "    return load_data()\n"
                "```"
            )

        if "/generate" in lowered_user or "crea un modulo cache.py" in lowered_user:
            return (
                "Objetivo: agregar un cache local con interfaz parecida a `nexo/storage.py`.\n\n"
                "Notas de integracion: el nuevo modulo queda listo para importarse desde otros componentes.\n\n"
                "```python path=cache.py\n"
                "def load_data():\n"
                "    return {'cached': True}\n"
                "```"
            )

        if "configuracion" in lowered_user or "settings" in lowered_user:
            if "nexo/settings.py" not in active_context:
                return "No encuentro todavia el archivo de configuracion esperado."
            return (
                "La configuracion se carga en `nexo/settings.py` mediante `load_settings()`.\n"
                "Ese archivo fue recuperado del contexto del repo."
            )

        return "Respuesta de integracion no prevista."

    @staticmethod
    def _revision_response(lowered_user: str) -> str:
        if "path=" in lowered_user:
            return (
                "Diagnostico corregido.\n\n"
                "```python path=app.py\n"
                "from nexo.storage import load_data\n\n"
                "def main():\n"
                "    return load_data()\n"
                "```"
            )
        return "Respuesta revisada."
