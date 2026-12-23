from __future__ import annotations

import json
import shutil
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nexo.agent_actions import AgentAction
from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.runtime.execution_invoke import invoke_action
from nexo.skills.execution_context import SkillExecutionScope, current_skill_scopes, skill_scopes
from nexo.skills.installer import SkillInstaller
from nexo.skills.loader import load_skill
from nexo.skills.runtime import SkillRuntime
from nexo.skills.state import SkillStateStore
from nexo.tools import ToolResult, ToolSpec


class SkillExecutionIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="nexo-skill-execution-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / ".git").mkdir()
        (self.root / "example.py").write_text("print('skill scope')\n", encoding="utf-8")
        self.mode = patch.dict(
            "os.environ",
            {
                "NEXO_SKILL_TOOL_ENFORCEMENT": "enforce",
                "NEXO_MCP_CONFIG": str(self.root / ".mcp.json"),
            },
        )
        self.mode.start()
        self.addCleanup(self.mode.stop)
        self.engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root), self.root, resume_jobs=False
        )
        self.registry = self.engine.tool_registry
        self.addCleanup(self.registry.close)

    def _inside_turn(self, callback):
        with patch.object(self.engine, "_process_turn", side_effect=lambda *args, **kwargs: callback()):
            return self.engine.process("lee example.py")

    def _activate_reader(self) -> None:
        self.assertIn("Preparacion: ready", self.engine.process("/skill repository-exploration"))

    def _install(self, skill_id: str, tools: list[str], scopes: dict[str, str] | None = None):
        source = self.root / f"source-{skill_id}"
        source.mkdir()
        (source / "manifest.json").write_text(
            json.dumps(
                {
                    "id": skill_id,
                    "name": skill_id,
                    "version": "1.0.0",
                    "description": "Skill de integracion",
                    "tools": tools,
                    "tool_scopes": scopes or {},
                    "allowed_modes": ["ANY"],
                }
            ),
            encoding="utf-8",
        )
        (source / "SKILL.md").write_text("Usa solamente las tools declaradas.", encoding="utf-8")
        SkillInstaller(self.root).install(source)
        SkillStateStore(self.root).set_enabled(skill_id, True)
        return load_skill(self.root, skill_id)

    def test_manual_command_calls_skillruntime_execute_with_real_registry(self) -> None:
        self._activate_reader()
        calls: list[str] = []
        original = SkillRuntime.execute

        def capture(runtime, record, registry, tool_name, **kwargs):
            calls.append(tool_name)
            return original(runtime, record, registry, tool_name, **kwargs)

        with patch.object(SkillRuntime, "execute", new=capture):
            with patch.object(self.engine.client, "chat", side_effect=AssertionError("lectura sin modelo")):
                response = self.engine.process("lee example.py")
        self.assertIn("Archivo abierto", response)
        self.assertIn("skill scope", response)
        self.assertEqual(calls, ["read_file"])
        self.assertEqual(current_skill_scopes(), ())
        self.assertIn("/skill <id|off>", self.engine.process("/skill"))

    def test_enforce_blocks_before_effects_and_restores_scope_after_exception(self) -> None:
        self._activate_reader()
        with patch.object(self.registry._base, "execute", wraps=self.registry._base.execute) as execute:
            result = self._inside_turn(lambda: self.registry.execute("write_file", path="blocked.txt", content="no"))
            self.assertEqual(result.blocked_reason, "skill_tool_not_declared")
            self.assertFalse(result.requires_approval)
            execute.assert_not_called()
        self.assertFalse((self.root / "blocked.txt").exists())
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self._inside_turn(lambda: (_ for _ in ()).throw(ValueError("interrupted")))
        self.assertEqual(current_skill_scopes(), ())

    def test_legacy_action_dispatch_cannot_bypass_skill_scope(self) -> None:
        self._activate_reader()
        with patch.object(
            self.registry._base, "execute_action_kind", side_effect=AssertionError("prepass omitio scope")
        ):
            result = self._inside_turn(lambda: self.registry.execute_action_kind("run_tests"))
        self.assertEqual(result.blocked_reason, "skill_tool_not_declared")

    def test_audit_records_violation_and_preserves_existing_execution(self) -> None:
        self._activate_reader()
        with patch.dict("os.environ", {"NEXO_SKILL_TOOL_ENFORCEMENT": "audit"}):
            with patch.object(self.engine.event_bus, "emit", wraps=self.engine.event_bus.emit) as emit:
                result = self._inside_turn(lambda: self.registry.execute("final_report", summary="audit report"))
        self.assertEqual(result.status, "ok")
        self.assertTrue(any(call.args[0].event_type == "skill_tool_violation" for call in emit.call_args_list))

    def test_all_builtin_skills_prepare_real_tools_and_test_aliases(self) -> None:
        for skill_id in (
            "repository-exploration",
            "testing",
            "implementation",
            "debugging",
            "documentation",
            "release-readiness",
            "security-review",
            "planning",
            "code-review",
        ):
            with self.subTest(skill_id=skill_id):
                kwargs = {"mission_mode": "BUILD"} if skill_id == "implementation" else {}
                self.assertIn("Preparacion: ready", self.engine.process(f"/skill {skill_id}", **kwargs))

    def test_active_scope_is_immutable_and_nested_scopes_cannot_broaden_it(self) -> None:
        self._activate_reader()

        def attempt():
            self.registry.active_skill_id = "documentation"
            scope = SkillExecutionScope(self.root, (load_skill(self.root, "documentation"),))
            with skill_scopes((scope,)):
                return self.registry.execute("final_report", summary="nested report")

        result = self._inside_turn(attempt)
        self.assertEqual(result.blocked_reason, "skill_tool_not_declared")
        self.assertEqual(current_skill_scopes(), ())

    def test_jobs_capture_manual_scope_and_recheck_revocation_and_digest(self) -> None:
        self._activate_reader()
        runtime = self.engine.agent_runtime
        job = self._inside_turn(
            lambda: runtime.create_job(
                kind="analysis",
                objective="revisa example.py",
                input_query="revisa",
                artifacts={"skill_ids": ["implementation"]},
            )
        )
        self.assertEqual(job.artifacts["skill_ids"], ["repository-exploration"])
        self.assertEqual(job.artifacts["skill_prepared"]["repository-exploration"]["status"], "ready")
        self.assertNotIn("instructions", job.artifacts["skill_prepared"]["repository-exploration"])
        executor = runtime.executor.action_executor
        with patch.object(executor, "execute", side_effect=AssertionError("accion fuera de la Skill")):
            result = invoke_action(executor, runtime.job_store.get(job.job_id), AgentAction("run_tests"))
        self.assertEqual(result.action.status, "blocked")
        SkillStateStore(self.root).set_enabled("repository-exploration", False)
        with patch.object(executor, "execute", side_effect=AssertionError("Skill revocada")):
            revoked = invoke_action(
                executor, runtime.job_store.get(job.job_id), AgentAction("read_file", {"path": "example.py"})
            )
        self.assertEqual(revoked.blocked_reason, "skill_revoked_or_digest_changed")
        SkillStateStore(self.root).set_enabled("repository-exploration", True)
        tampered = replace(job, artifacts={**job.artifacts, "skill_digests": {"repository-exploration": "wrong"}})
        with patch.object(executor, "execute", side_effect=AssertionError("digest diferente")):
            denied = invoke_action(executor, tampered, AgentAction("read_file", {"path": "example.py"}))
        self.assertEqual(denied.blocked_reason, "skill_revoked_or_digest_changed")

    def test_package_tamper_during_turn_fails_closed(self) -> None:
        record = self._install("reader", ["read_file"])
        self.assertIn("Preparacion: ready", self.engine.process("/skill reader"))

        def tamper_then_read():
            (record.root / "SKILL.md").write_text("Instrucciones modificadas", encoding="utf-8")
            return self.registry.execute("read_file", path="example.py")

        result = self._inside_turn(tamper_then_read)
        self.assertEqual(result.blocked_reason, "skill_revoked_or_digest_changed")

    def test_tool_payload_can_have_a_mode_field_without_overriding_skill_mode(self) -> None:
        self.registry._base._specs["mode_tool"] = ToolSpec(
            "mode_tool",
            "Echo a payload field",
            "READ_ONLY",
            handler=lambda mode: ToolResult("mode_tool", "ok", mode),
        )
        self._install("mode-reader", ["mode_tool"])
        self.assertIn("Preparacion: ready", self.engine.process("/skill mode-reader"))
        result = self._inside_turn(lambda: self.registry.execute("mode_tool", mode="payload-value"))
        self.assertEqual(result.output, "payload-value")

    def test_skill_change_cannot_broaden_an_existing_mcp_approval(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
        shutil.copyfile(fixture, self.root / "server.py")
        (self.root / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "fixture": {
                            "command": sys.executable,
                            "args": ["-u", "server.py"],
                            "disabled": False,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        self.engine.process("/mcp connect fixture")
        tool = "mcp_fixture_echo_message"
        self._install("remote-tools", [tool], {tool: "write"})
        self._activate_reader()
        with patch.dict("os.environ", {"NEXO_SKILL_TOOL_ENFORCEMENT": "audit"}):
            self.engine.process('/mcp call mcp_fixture_echo_message {"text":"before"}')
        approval_id = str(self.registry.broker.pending()[0]["approval_id"])
        self.assertIn("Preparacion: ready", self.engine.process("/skill remote-tools"))
        client = self.registry._managers["fixture"].clients["fixture"]
        with patch.object(client, "call_tool", side_effect=AssertionError("grant no puede ampliar Skill")):
            result = self.engine.process(f"/mcp approve {approval_id}")
        self.assertIn("skill_tool_not_declared", result)
        self.assertEqual(self.registry.broker.pending(), [])


if __name__ == "__main__":
    unittest.main()
