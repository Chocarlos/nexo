"""Pruebas P3.2 + C4: ejecutor generico, salida 2, on_failure=block y hooks sobre MCP saliente."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from nexo.agent_actions import AgentAction
from nexo.conversation_scope import PermissionMode
from nexo.hooks import HookRegistry
from nexo.inventory import ProjectInventory
from nexo.mcp_runtime import McpRuntimeRegistry
from tests.test_bridge_library_actions import client  # noqa: F401 - fixture de produccion
from tests.test_file_mutation_workspace_fences import Env


def _approve_hook(
    project,
    event: str,
    script_name: str,
    code: str,
    *,
    hook_id: str,
    matcher: str = "*",
    on_failure: str = "",
) -> None:
    path = project.profile.root_path / script_name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")
    hooks = HookRegistry(project)
    staged = hooks.request_registration(
        event,
        script_name,
        hook_id=hook_id,
        matcher=matcher,
        on_failure=on_failure,
    )
    assert staged.status == "awaiting_approval"
    approved = hooks.approve_registration(hook_id, confirmation_token=staged.confirmation_token, origin="human")
    assert approved.status == "approved"


def _real_env(tmp_path: Path) -> Env:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    (env.working / "t.txt").write_text("base\n", encoding="utf-8")
    inv = ProjectInventory(project_context=env.context, index_file=env.context.profile.index_file, max_file_chars=8000)
    inv.refresh()
    env.registry.inventory = inv
    return env


class TestGenericExecutorHookOnFailure:
    def test_pre_tool_exit_2_denies_in_action_executor_and_records_outcome(self, tmp_path: Path) -> None:
        env = _real_env(tmp_path)
        _approve_hook(
            env.context,
            "PreToolUse",
            "hooks/deny_read.py",
            "import sys\nsys.stderr.write('bloqueo exit 2\\n')\nsys.exit(2)\n",
            hook_id="deny-read",
            matcher="read_file",
        )
        res = env.executor.execute(AgentAction(action_type="read_file", args={"path": "t.txt"}))
        assert res.action.status == "blocked"
        assert res.blocked_reason == "hook_hard_deny"
        info = HookRegistry(env.context).inspect_status("deny-read")
        assert info is not None and info.last_status == "denied"

    @pytest.mark.parametrize(
        ("phase", "policy", "expect_blocked"),
        [
            ("PreToolUse", "block", True),
            ("PreToolUse", "warn", False),
            ("PostToolUse", "block", True),
            ("PostToolUse", "warn", False),
        ],
    )
    def test_pre_and_post_on_failure_policy_in_generic_executor(
        self, tmp_path: Path, phase: str, policy: str, expect_blocked: bool
    ) -> None:
        env = _real_env(tmp_path)
        _approve_hook(
            env.context,
            phase,
            "hooks/policy_fail.py",
            "import sys\nsys.stderr.write('OPENAI_API_KEY=sk-proj-secret1234567890abcdef\\n')\nsys.exit(1)\n",
            hook_id="policy-hook",
            matcher="read_file",
            on_failure=policy,
        )
        res = env.executor.execute(AgentAction(action_type="read_file", args={"path": "t.txt"}))
        if expect_blocked:
            assert res.action.status == "blocked"
            assert res.blocked_reason == "hook_on_failure_block_exit_1"
        else:
            assert res.action.status == "completed"
            assert res.blocked_reason == ""
            if phase == "PostToolUse":
                assert res.action.result is not None
                assert res.action.result.get("post_tool_hooks", [])[0]["status"] == "warn"
        info = HookRegistry(env.context).inspect_status("policy-hook")
        assert info is not None and "sk-proj-" not in info.last_output


class TestOutgoingMcpHooksPreAndPost:
    def test_pre_tool_hook_blocks_mcp_stage_before_broker_request(self, client, tmp_path, monkeypatch) -> None:
        root = tmp_path / "a"
        root.mkdir(exist_ok=True)
        config = root / ".mcp.json"
        config.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "fixture": {
                            "command": sys.executable,
                            "args": ["-u", str(Path(__file__).parent / "fixtures" / "mcp_stdio_server.py")],
                            "disabled": False,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("NEXO_MCP_CONFIG", str(config))
        client.call("approval.list")
        registry = client.engines["a"].tool_registry
        assert isinstance(registry, McpRuntimeRegistry)
        registry.connect("fixture")

        project = client.engines["a"].project_context
        _approve_hook(
            project,
            "PreToolUse",
            "hooks/pre_block.py",
            "import sys\nsys.stderr.write('pre deny\\n')\nsys.exit(1)\n",
            hook_id="mcp-pre-block",
            matcher="mcp_fixture_*",
            on_failure="block",
        )
        remote = registry._managers["fixture"].clients["fixture"]
        with patch.object(remote, "call_tool", wraps=remote.call_tool) as remote_call:
            staged = registry.call_from_host("mcp_fixture_echo_message", {"text": "blocked-before-stage"})
        assert staged.status == "blocked"
        assert staged.blocked_reason == "hook_on_failure_block_exit_1"
        assert registry.broker.pending() == []
        assert remote_call.call_count == 0
