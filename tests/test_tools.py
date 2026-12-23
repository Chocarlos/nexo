from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.action_contracts import ActionKind
from nexo.activity import ActivityLogger
from nexo.inventory import ProjectInventory
from nexo.mcp_adapter import McpAdapter
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import ACTION_REGISTRY, LEGACY_TOOL_EQUIVALENTS, AgentToolRegistry, ToolResult, ToolSpec
from nexo.validator import ResponseValidator


class AgentToolRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"tools-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir()
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / "app.py").write_text("def value():\n    return 1\n", encoding="utf-8")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_app.py").write_text(
            "import unittest\n\nclass AppTests(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1, 1)\n",
            encoding="utf-8",
        )
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
        )
        self.inventory.refresh()
        self.patcher = RepoPatcher(self.project_context)
        self.shell_runner = SafeShellRunner(self.project_context.profile.root_path, timeout_seconds=20)
        self.validator = ResponseValidator(
            project_context=self.project_context,
            inventory=self.inventory,
            patcher=self.patcher,
        )
        self.registry = AgentToolRegistry(
            project_context=self.project_context,
            inventory=self.inventory,
            patcher=self.patcher,
            shell_runner=self.shell_runner,
            verifier=PostPatchVerifier(
                inventory=self.inventory,
                validator=self.validator,
                shell_runner=self.shell_runner,
                activity_logger=ActivityLogger(self.project_context.profile.log_file),
            ),
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_reads_file_without_open_command(self) -> None:
        result = self.registry.execute("read_file", path="app.py")

        self.assertTrue(result.ok)
        self.assertEqual(result.artifacts["path"], "app.py")
        self.assertIn("def value", result.output)

    def test_execute_action_kind_uses_explicit_registry(self) -> None:
        result = self.registry.execute_action_kind(ActionKind.READ_FILE, path="app.py")

        self.assertTrue(result.ok)
        self.assertEqual(result.name, "read_file")
        self.assertIn("def value", result.output)

    def test_retrieves_context_without_where_command(self) -> None:
        result = self.registry.execute("retrieve_context", query="value app")

        self.assertTrue(result.ok)
        self.assertIn("app.py", result.artifacts["selected_paths"])

    def test_runs_tests_without_run_command(self) -> None:
        result = self.registry.execute("run_tests")

        self.assertTrue(result.ok)
        self.assertEqual(result.artifacts["returncode"], 0)
        self.assertIn("-m pytest", result.artifacts["command"])

    def _registry_with_profile(self, risk_profile: str) -> AgentToolRegistry:
        return AgentToolRegistry(
            project_context=self.project_context,
            inventory=self.inventory,
            patcher=self.patcher,
            shell_runner=self.shell_runner,
            verifier=PostPatchVerifier(
                inventory=self.inventory,
                validator=self.validator,
                shell_runner=self.shell_runner,
                activity_logger=ActivityLogger(self.project_context.profile.log_file),
            ),
            risk_profile=risk_profile,
        )

    def test_applies_safe_patch_without_apply_command(self) -> None:
        # El auto-aplicado de un patch 'confirm' es la conducta del perfil mas
        # permisivo (developer/full_auto_dev); en safe_auto se exige aprobacion.
        registry = self._registry_with_profile("developer")
        patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="app.py",
                    content="def value():\n    return 2\n",
                    language="python",
                    operation="replace",
                ),
            )
        )

        result = registry.execute("apply_patch", pending_patch=patch, _source="agent_runtime")

        self.assertTrue(result.ok)
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), "def value():\n    return 2\n")

    def test_safe_patch_requires_approval_under_default_profile(self) -> None:
        # Con el perfil por defecto (safe_auto) el mismo patch 'confirm' NO se
        # auto-aplica: pausa para aprobacion explicita (hardening C-2).
        patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="app.py",
                    content="def value():\n    return 3\n",
                    language="python",
                    operation="replace",
                ),
            )
        )

        result = self.registry.execute("apply_patch", pending_patch=patch, _source="agent_runtime")

        self.assertFalse(result.ok)
        self.assertTrue(result.requires_approval)
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), "def value():\n    return 1\n")

    def test_internal_tools_not_exposed_via_external_surfaces(self) -> None:
        # repair_patch es interna del repair loop: no debe ser invocable por HTTP/MCP.
        self.assertFalse(self.registry.get("repair_patch").http_exposed)
        self.assertTrue(self.registry.get("read_file").http_exposed)
        self.assertTrue(self.registry.get("apply_patch").http_exposed)

    def test_mcp_adapter_blocks_internal_only_tool(self) -> None:
        adapter = McpAdapter(tool_registry=self.registry, enabled=True)
        blocked = adapter.call_tool("repair_patch")
        self.assertEqual(blocked.status, "blocked")
        self.assertIn("no expuesta", blocked.reason)
        # Una tool expuesta no se bloquea por el gate de exposicion.
        ok = adapter.call_tool("read_file", args={"path": "app.py"})
        self.assertEqual(ok.status, "ok")

    def test_tool_exception_reason_is_redacted(self) -> None:
        def boom() -> ToolResult:
            raise RuntimeError("api_key=sk-12345678901234567890")

        self.registry._specs["boom"] = ToolSpec(
            name="boom",
            description="boom",
            risk_class="READ_ONLY",
            handler=boom,
        )

        result = self.registry.execute("boom")

        self.assertEqual(result.status, "failed")
        self.assertIn("api_key=[REDACTED]", result.blocked_reason)
        self.assertNotIn("sk-12345678901234567890", result.blocked_reason)

    def test_mcp_adapter_redacts_blocked_reason(self) -> None:
        def blocked() -> ToolResult:
            return ToolResult(name="blocked", status="blocked", blocked_reason="token=supersecret")

        self.registry._specs["blocked"] = ToolSpec(
            name="blocked",
            description="blocked",
            risk_class="READ_ONLY",
            handler=blocked,
        )
        adapter = McpAdapter(tool_registry=self.registry, enabled=True)

        result = adapter.call_tool("blocked")

        self.assertEqual(result.status, "blocked")
        self.assertIn("token=[REDACTED]", result.reason)
        self.assertNotIn("supersecret", result.reason)

    def test_public_specs_excludes_internal_tools(self) -> None:
        # Discovery publico: las tools internas no se anuncian (GAP-NEXO-007).
        public = {spec.name for spec in self.registry.public_specs()}
        all_names = {spec.name for spec in self.registry.specs}
        self.assertNotIn("repair_patch", public)
        self.assertIn("read_file", public)
        self.assertIn("apply_patch", public)
        self.assertTrue(public <= all_names)  # subconjunto de specs

    def test_mcp_discovery_hides_internal_tools(self) -> None:
        adapter = McpAdapter(tool_registry=self.registry, enabled=True)
        names = {descriptor.name for descriptor in adapter.list_tools()}
        self.assertNotIn("repair_patch", names)
        self.assertIn("read_file", names)

    def test_sensitive_patch_requires_approval(self) -> None:
        patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path=".env",
                    content="TOKEN=secret\n",
                    language="text",
                    operation="create",
                ),
            )
        )

        result = self.registry.execute("apply_patch", pending_patch=patch)

        self.assertEqual(result.status, "blocked")
        self.assertTrue(result.requires_approval)
        self.assertFalse((self.root / ".env").exists())

    def test_external_surface_blocked_without_approval(self) -> None:
        # GAP-NEXO-007: backstop central. Una superficie externa (http) que invoque
        # una tool con side_effects sin approved=True es bloqueada por execute(),
        # aunque omitiera su gate aguas arriba.
        patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="app.py",
                    content="x = 1\n",
                    language="python",
                    operation="replace",
                ),
            )
        )
        result = self.registry.execute("apply_patch", pending_patch=patch, _source="http")
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.blocked_reason, "approval_required_external_surface")
        self.assertTrue(result.requires_approval)

    def test_external_surface_with_approval_passes_backstop(self) -> None:
        # Con approved=True (lo que inyecta el surface tras decidir la politica) el
        # backstop deja pasar; la decision final la toma el handler/politica.
        patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="app.py",
                    content="def value():\n    return 5\n",
                    language="python",
                    operation="replace",
                ),
            )
        )
        result = self.registry.execute("apply_patch", pending_patch=patch, _source="mcp", approved=True)
        self.assertNotEqual(result.blocked_reason, "approval_required_external_surface")

    def test_internal_caller_not_gated_by_external_backstop(self) -> None:
        # Un caller interno declara su fuente y NO es gateado por el backstop;
        # el auto-apply legitimo de la politica sigue vivo (perfil developer).
        registry = self._registry_with_profile("developer")
        patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="app.py",
                    content="def value():\n    return 9\n",
                    language="python",
                    operation="replace",
                ),
            )
        )
        result = registry.execute("apply_patch", pending_patch=patch, _source="agent_runtime")
        self.assertTrue(result.ok)

    def test_missing_source_does_not_inherit_internal_patch_authority(self) -> None:
        registry = self._registry_with_profile("developer")
        patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="app.py",
                    content="forged",
                    language="python",
                    operation="replace",
                ),
            )
        )
        result = registry.execute("apply_patch", pending_patch=patch)
        self.assertFalse(result.ok)
        self.assertEqual(result.blocked_reason, "approval_required_external_surface")
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), "def value():\n    return 1\n")

    def test_legacy_command_equivalence_map_points_to_internal_tools(self) -> None:
        expected = {
            "/open": "read_file",
            "/where": "retrieve_context",
            "/run": "run_tests",
            "/patch": "preview_patch",
            "/apply": "apply_patch",
            "/tick": "MissionController",
            "/generate": "IntentClassifier",
            "/mode": "IntentClassifier",
            "/inventory": "inspect_project",
            "/project": "/status",
        }

        for command, tool_fragment in expected.items():
            self.assertIn(command, LEGACY_TOOL_EQUIVALENTS)
            self.assertIn(tool_fragment, LEGACY_TOOL_EQUIVALENTS[command]["tool"])

    def test_action_registry_covers_tool_backed_action_kinds(self) -> None:
        for kind in (
            ActionKind.READ_FILE,
            ActionKind.RUN_TESTS,
            ActionKind.APPLY_PATCH,
            ActionKind.REPAIR_PATCH,
            ActionKind.FINAL_REPORT,
        ):
            with self.subTest(kind=kind.value):
                self.assertIn(kind, ACTION_REGISTRY)


if __name__ == "__main__":
    unittest.main()
