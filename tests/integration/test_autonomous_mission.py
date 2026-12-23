from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.config import Settings
from nexo.core import ChatbotEngine


class AutonomousMissionIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"autonomous-mission-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir()
        (self.root / "health.py").write_text("def ok():\n    return True\n", encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_natural_create_starts_mission_without_generate_command(self) -> None:
        with patch.object(self.engine.client, "chat", return_value="Implementacion preparada sin cambios."):
            response = self.engine.process("crea un modulo simple con test")

        self.assertIn("Mision autonoma iniciada", response)
        missions = list(self.engine.project_context.profile.data_dir.glob("missions/mission_*.json"))
        self.assertTrue(missions)
        jobs = self.engine.agent_runtime.list_jobs()
        self.assertTrue(any(job.autonomous for job in jobs))

    def test_legacy_open_is_guidance_in_normal_mode(self) -> None:
        response = self.engine.process("/open health.py")

        self.assertIn("Ya no necesitas abrir archivos manualmente", response)

    def test_explanation_does_not_start_autonomous_mission(self) -> None:
        with patch.object(self.engine.client, "chat", return_value="Este archivo define health.ok()."):
            response = self.engine.process("explicame que hace este archivo")

        self.assertNotIn("Mision autonoma iniciada", response)

    def test_dragged_file_uses_tools_without_open_command(self) -> None:
        def fail_command_handler(*args, **kwargs):
            raise AssertionError("raw local paths must not be routed through command_handler")

        with patch.object(self.engine.command_handler, "try_handle", side_effect=fail_command_handler):
            response = self.engine.process(f'"{self.root / "health.py"}"')

        self.assertIn("Archivo abierto", response)
        self.assertIn("def ok", response)

    def test_natural_language_mission_does_not_call_legacy_commands(self) -> None:
        original_try_handle = self.engine.command_handler.try_handle
        command_inputs: list[str] = []

        def guarded_try_handle(user_input, context, **kwargs):
            command_inputs.append(str(user_input))
            self.assertFalse(
                str(user_input).strip().lower().startswith(("/open", "/where", "/run", "/patch", "/apply", "/tick"))
            )
            return original_try_handle(user_input, context, **kwargs)

        with patch.object(self.engine.command_handler, "try_handle", side_effect=guarded_try_handle):
            with patch.object(self.engine.client, "chat", return_value="Revision completada sin cambios."):
                response = self.engine.process("revisa el sistema de jobs, corrige lo seguro y deja tests pasando")

        self.assertIn("Mision autonoma iniciada", response)
        self.assertTrue(command_inputs)
        missions = list(self.engine.project_context.profile.data_dir.glob("missions/mission_*.json"))
        self.assertTrue(missions)


if __name__ == "__main__":
    unittest.main()
