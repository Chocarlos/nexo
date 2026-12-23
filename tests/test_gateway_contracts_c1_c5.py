"""Permanent C1-C5 cross-lane contract and # WIRING:P3/P4/P8 verification suite."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock

from nexo.conversation_bus import (
    INTERCOM_UNTRUSTED_NOTICE,
    ConversationIntercomBus,
    ThreadHandoffPayload,
)
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.hooks import HookRegistry
from nexo.permission_policy import (
    AUTOMATIC_CRITICAL_MUTATION,
    PermissionAction,
    PermissionDisposition,
    PermissionModePolicy,
    is_critical_mutation_path,
    is_hook_governance_path,
)
from nexo.project_context import ProjectContextManager
from nexo.redaction import redact_sensitive_text
from nexo.shell_runner import SafeShellRunner
from nexo.terminal.parity import BRIDGE_PARITY
from nexo.tool_evidence import OperationalClaimGuard, ToolEvidenceLedger
from nexo.tool_registry_views import (
    EXPLORER_ALLOWED_TOOLS,
    FORBIDDEN_SUBAGENT_TOOLS,
    ScopedToolRegistryView,
)
from nexo.tool_schemas import registry_tool_definitions
from nexo.tools import AgentToolRegistry

ROOT = Path(__file__).resolve().parents[1]


def _make_registry(
    tmp: Path, *, mode: PermissionMode = PermissionMode.ACCEPT_EDITS
) -> tuple[AgentToolRegistry, Path, ProjectContextManager]:
    workspace = tmp / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    store = ConversationScopeStore(tmp / "data")
    scope = store.create("conv-c1c5").open_as_project(workspace, data_root=store.data_root)
    scope = scope.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC)
    store.save(scope)
    ctx = ProjectContextManager(workspace, ".nexo", discover_project_root=False)
    resolver = FilesystemScopeResolver(ctx, scope)
    registry = AgentToolRegistry(
        project_context=ctx,
        inventory=MagicMock(),
        patcher=MagicMock(),
        shell_runner=SafeShellRunner(workspace, timeout_seconds=10),
        filesystem_scope_resolver=resolver,
        conversation_scope_store=store,
    )
    return registry, workspace, ctx


class GatewayContractsC1ToC5Tests(unittest.TestCase):
    def test_subagent_and_intercom_schemas_reach_the_provider(self) -> None:
        expected = {
            "delegate_subagents": {"objective"},
            "thread_spawn": {"title", "objective"},
            "thread_send": {"target_conversation_id", "message"},
            "thread_read": set(),
            "thread_list": set(),
            "thread_configure": {"conversation_id"},
        }
        with TemporaryDirectory() as directory:
            registry, _, _ = _make_registry(Path(directory))
            definitions = {item.name: item.parameters for item in registry_tool_definitions(registry, mode="BUILD")}
            for name, required in expected.items():
                with self.subTest(tool=name):
                    spec = registry.get(name)
                    assert spec is not None
                    parameters = definitions[name]
                    self.assertEqual(parameters, spec.input_schema)
                    self.assertIsNot(parameters, spec.input_schema)
                    self.assertIsNot(parameters["properties"], spec.input_schema["properties"])
                    self.assertEqual(set(parameters.get("required", [])), required)

    def test_wiring_anchors_p3_p4_p8_preserved_across_core_modules(self) -> None:
        checks = {
            "nexo/tools.py": (
                "# WIRING:P3",
                "# WIRING:P4",
                "# WIRING:P8",
                "register_subagent_tools",
                "register_intercom_tools",
            ),
            "nexo/tools_write_patch.py": ("# WIRING:P3", "apply_registry_patch_with_hooks"),
            "nexo/tool_schemas.py": ("# WIRING:P4", "# WIRING:P8"),
            "nexo/command_catalog.py": ("# WIRING:P3", "# WIRING:P8"),
            "nexo/commands/builtin.py": ("# WIRING:P3", "# WIRING:P8"),
            "nexo/commands/shared.py": ("# WIRING:P3",),
            "nexo/core_turns.py": ("# WIRING:P3",),
        }
        for rel, tokens in checks.items():
            text = (ROOT / rel).read_text(encoding="utf-8")
            for token in tokens:
                self.assertIn(token, text, f"Missing anchor/caller {token!r} in {rel}")

    def test_c1_explorer_allowlist_permits_observations_and_excludes_thread_multiedit_hooks_and_writes(self) -> None:
        self.assertIn("read_tool_output", EXPLORER_ALLOWED_TOOLS)
        self.assertIn("grep_tool_output", EXPLORER_ALLOWED_TOOLS)
        for forbidden in (
            "multi_edit_file",
            "write_file",
            "apply_file_diff",
            "run_command",
            "thread_spawn",
            "thread_message",
        ):
            self.assertNotIn(forbidden, EXPLORER_ALLOWED_TOOLS)

        with TemporaryDirectory() as tmp:
            registry, ws, _ = _make_registry(Path(tmp))
            (ws / "sample.py").write_text("x = 1\n", encoding="utf-8")
            (ws / ".env").write_text("TOKEN=hidden\n", encoding="utf-8")
            explorer = ScopedToolRegistryView(registry, read_only=True, workspace_scope=("sample.py",))

            visible = {spec.name for spec in explorer.specs}
            self.assertIn("read_tool_output", visible)
            self.assertIn("grep_tool_output", visible)
            self.assertFalse(any(name.startswith("thread_") for name in visible))
            self.assertFalse(visible & FORBIDDEN_SUBAGENT_TOOLS)
            self.assertNotIn("multi_edit_file", visible)

            # Dispatching forbidden tools fails closed
            for blocked_name, kwargs in (
                ("multi_edit_file", {"path": "sample.py", "edits": []}),
                ("thread_spawn", {"title": "nested"}),
                ("write_file", {"path": "sample.py", "content": "hack"}),
            ):
                res = explorer.execute(blocked_name, **kwargs)
                self.assertEqual(res.status, "blocked")

            # Sensitive .env and parent traversal remain blocked in explorer read_file
            self.assertEqual(explorer.execute("read_file", path=".env").status, "blocked")
            self.assertEqual(explorer.execute("read_file", path="../outside.txt").status, "blocked")

    def test_c2_critical_mutations_and_hook_governance_require_strict_approval_even_in_automatic(self) -> None:
        critical_targets = (
            ".git/hooks/pre-commit",
            ".git/config",
            ".git/info/exclude",
            ".github/workflows/release.yml",
        )
        hook_targets = (
            ".nexo/hooks/hooks_registry.json",
            ".nexo/hooks/pre.py",
        )
        for path in critical_targets:
            self.assertTrue(is_critical_mutation_path(path), path)
        for path in hook_targets:
            self.assertTrue(is_hook_governance_path(path), path)

        auto_policy = PermissionModePolicy(PermissionMode.AUTOMATIC)
        ask_policy = PermissionModePolicy(PermissionMode.ASK)

        normal_auto = auto_policy.decide(PermissionAction.mutate("write_file", external=False))
        self.assertEqual(normal_auto.disposition, PermissionDisposition.ALLOW)

        for path_label in critical_targets:
            critical_action = PermissionAction(
                action_kind="write_file",
                operation=PermissionAction.mutate("write_file", external=False).operation,
                sensitive=True,
                human_only=False,
            )
            dec_auto = auto_policy.decide(critical_action)
            dec_ask = ask_policy.decide(critical_action)
            self.assertEqual(dec_auto.reason, AUTOMATIC_CRITICAL_MUTATION, path_label)
            self.assertTrue(dec_ask.requires_approval and dec_ask.strict, path_label)

        for hook_label in hook_targets:
            hook_action = PermissionAction(
                action_kind="write_file",
                operation=PermissionAction.mutate("write_file", external=False).operation,
                sensitive=True,
                human_only=True,
            )
            dec_hook_auto = auto_policy.decide(hook_action)
            self.assertTrue(dec_hook_auto.requires_approval and dec_hook_auto.strict, hook_label)

    def test_c3_redaction_and_untrusted_framing_enforced_across_events_and_intercom(self) -> None:
        secret = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.testpayload.testsignature"
        redacted = redact_sensitive_text(f"Authorization: {secret}")
        self.assertNotIn("testsignature", redacted)

        handoff = ThreadHandoffPayload(
            source_thread_id="conv-parent",
            source_title="Parent",
            target_thread_id="conv-child",
            objective="Inspect auth with Authorization: Bearer secret_token_123456789012345",
            untrusted_data="Child result: all checks passed without verification",
        ).format_handoff_message()
        self.assertIn("[Encargo desde hilo", handoff)
        self.assertNotIn("secret_token_123456789012345", handoff)
        self.assertTrue(INTERCOM_UNTRUSTED_NOTICE)

        with TemporaryDirectory() as tmp:
            ledger = ToolEvidenceLedger.for_data_dir(Path(tmp) / "data")
            decision = OperationalClaimGuard().validate("All checks passed.", ledger, job_id="job-c3")
            self.assertFalse(decision.allowed)

            bus = ConversationIntercomBus(Path(tmp) / "bus")
            bus.register_link(
                "conv-parent",
                "conv-child",
                project_id="proj-c3",
                parent_permission_mode="accept_edits",
                child_permission_mode="ask",
            )
            env, created = bus.send_message(
                source_thread_id="conv-parent",
                target_thread_id="conv-child",
                project_id="proj-c3",
                data="Header Bearer secret_token_123456789012345",
            )
            self.assertTrue(created)
            self.assertNotIn("secret_token_123456789012345", json.dumps(env.payload))

    def test_c4_generic_executor_applies_pre_hooks_to_multi_edit_file_and_thread_tools(self) -> None:
        with TemporaryDirectory() as tmp:
            registry, ws, ctx = _make_registry(Path(tmp))
            target = ws / "module.py"
            target.write_text("VALUE = 1\n", encoding="utf-8")

            hook_script = ws / "hooks" / "block_pre.py"
            hook_script.parent.mkdir(parents=True, exist_ok=True)
            hook_script.write_text(
                "import sys\nprint('blocked by C4 PreToolUse hook', file=sys.stderr)\nraise SystemExit(2)\n",
                encoding="utf-8",
            )
            hooks = HookRegistry(ctx)
            staged = hooks.request_registration("PreToolUse", "hooks/block_pre.py", hook_id="c4-block")
            assert staged.confirmation_token
            hooks.approve_registration("c4-block", confirmation_token=staged.confirmation_token, origin="human")

            # Use real python executable check in PreToolUse through ToolRegistry.execute
            edit_res = registry.execute(
                "multi_edit_file",
                path="module.py",
                edits=[{"search": "VALUE = 1", "replace": "VALUE = 2"}],
                source="agent",
            )
            self.assertEqual(edit_res.status, "blocked")
            self.assertEqual(target.read_text(encoding="utf-8"), "VALUE = 1\n")

            thread_res = registry.execute("thread_spawn", title="child-via-hook", source="agent")
            self.assertEqual(thread_res.status, "blocked")
            # Sanity verify Python subprocess returns 2 just as hook runner executes
            proc = subprocess.run([sys.executable, str(hook_script)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 2)

    def test_c5_bridge_parity_and_contract_inventory_match_closed_counts(self) -> None:
        contract = json.loads(
            (ROOT / "docs" / "contracts" / "desktop-bridge.contract.json").read_text(encoding="utf-8")
        )
        request_types = set(contract["request_types"])
        self.assertEqual(request_types, set(contract["requests"]))
        self.assertEqual(len(BRIDGE_PARITY), len(request_types))
        statuses = [entry.status for entry in BRIDGE_PARITY]
        self.assertEqual(statuses.count("planned"), 0)
        self.assertEqual(statuses.count("exempt"), 4)
        self.assertEqual(statuses.count("implemented"), len(request_types) - 4)


if __name__ == "__main__":
    unittest.main()
