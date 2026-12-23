"""A01 (NEXO-2a4.1): revocacion durable cross-process HTTP <-> MCP y generacion de politica.

Valida que:
1. Un proceso MCP stdio vivo (`python -m nexo.mcp_server`) ve de inmediato la
   revocacion `automatic -> ask` emitida por HTTP (`POST /conversation/permission`)
   sin reiniciar, rechazando la siguiente mutacion sin aprobacion.
2. `McpProtocolServer._tools_call` rechaza campos reservados de aprobacion (-32602).
3. Cambiar el modo por HTTP (`automatic -> ask` o `accept_edits -> ask`) invalida
   tanto la autorizacion posterior (`/mcp approve` / `broker.approve`) como el
   consumo de un `approval_id` previo (incluso ya aprobado antes del cambio), tanto
   en el proceso vivo como tras reinicio, fallando cerrado con
   `stale_policy_generation` hasta emitir y aprobar estrictamente bajo la nueva
   generacion.
4. Cambiar el proyecto/alcance o corromper/eliminar `scope.json` falla cerrado.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.core import ChatbotEngine
from nexo.mcp_adapter import McpAdapter
from nexo.mcp_approval_broker import McpApprovalBroker
from nexo.mcp_server import McpProtocolServer, build_project_adapter, mcp_approvals_dir_for_engine
from nexo.risk_policy import ProjectRiskPolicy
from tests.http_test_utils import start_loopback_server

REPO_ROOT = Path(__file__).resolve().parents[1]


def _http_post(port: int, token: str, path: str, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        finally:
            exc.close()


def _http_get(port: int, token: str, path: str) -> tuple[int, dict[str, object]]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"Authorization": f"Bearer {token}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _rpc(proc: subprocess.Popen[str], request_id: int | None, method: str, params: dict[str, object] | None = None):
    assert proc.stdin is not None and proc.stdout is not None
    msg: dict[str, object] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if request_id is not None:
        msg["id"] = request_id
    proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    if request_id is None:
        return None
    line = proc.stdout.readline()
    assert line, (
        f"El servidor MCP stdio cerro stdout inesperadamente (stderr={proc.stderr.read() if proc.stderr else ''})"
    )
    return json.loads(line)


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    overrides = {
        "NEXO_GRAPH_ENABLED": "0",
        "EMBEDDINGS_ENABLED": "0",
        "NEXO_LICENSE_ENFORCEMENT": "0",
        "NEXO_LICENSE_FILE": str(tmp_path / "license.json"),
    }
    for key, val in overrides.items():
        monkeypatch.setenv(key, val)
    env = dict(os.environ)
    env.update(overrides)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT)
    return env


def test_live_mcp_process_sees_http_automatic_to_ask_revocation_immediately(
    tmp_path: Path, isolated_env: dict[str, str]
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("x = 1\n", encoding="utf-8")
    data_root = tmp_path / "data"
    cid = "a01-live-stdio"

    engine = ChatbotEngine.create_for_conversation(
        conversation_id=cid,
        data_root=data_root,
        primary_working_directory=project,
        open_as_project=True,
        resume_jobs=False,
    )
    token = "test-http-a01-token"
    server, port = start_loopback_server(engine.agent_runtime, engine=engine, auth_token=token)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-u",
            "-m",
            "nexo.mcp_server",
            "--workspace",
            str(project),
            "--data-root",
            str(data_root),
            "--conversation-id",
            cid,
            "--enable",
        ],
        cwd=str(REPO_ROOT),
        env=isolated_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        code, body = _http_post(
            port, token, "/conversation/permission", {"mode": "automatic", "warning_accepted": True}
        )
        assert code == 200 and body["permission_mode"] == "automatic"
        auto_gen = int(body["policy_generation"])

        init = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18"})
        assert init["result"]["serverInfo"]["name"] == "nexo"
        _rpc(proc, None, "notifications/initialized", {})

        # En automatic, el proceso MCP vivo escribe sin aprobacion previa.
        auto_write = _rpc(
            proc,
            2,
            "tools/call",
            {"name": "write_file", "arguments": {"path": "created_auto.txt", "content": "uno\n"}},
        )
        assert not auto_write["result"]["isError"]
        assert auto_write["result"]["structuredContent"]["status"] == "ok"
        assert (project / "created_auto.txt").read_text(encoding="utf-8") == "uno\n"

        # Revocacion cross-process via HTTP: automatic -> ask.
        code, revoked = _http_post(port, token, "/conversation/permission", {"mode": "ask"})
        assert code == 200 and revoked["permission_mode"] == "ask"
        assert int(revoked["policy_generation"]) > auto_gen

        # En el MISMO proceso MCP vivo (sin reiniciar), la siguiente mutacion se rechaza.
        blocked_write = _rpc(
            proc,
            3,
            "tools/call",
            {"name": "write_file", "arguments": {"path": "blocked_ask.txt", "content": "dos\n"}},
        )
        assert blocked_write["result"]["isError"] is True
        sc = blocked_write["result"]["structuredContent"]
        assert sc["status"] == "approval_required"
        assert str(sc["approval_id"]).startswith("mcpappr_")
        assert not (project / "blocked_ask.txt").exists()

        # El recurso nexo://conversation del proceso MCP vivo refleja ask y la nueva generacion.
        conv_res = _rpc(proc, 4, "resources/read", {"uri": "nexo://conversation"})
        conv_payload = json.loads(conv_res["result"]["contents"][0]["text"])
        assert conv_payload["permission_mode"] == "ask"
        assert int(conv_payload["policy_generation"]) == int(revoked["policy_generation"])

        # McpProtocolServer._tools_call sigue bloqueando campos reservados del modelo.
        forged = _rpc(
            proc,
            5,
            "tools/call",
            {
                "name": "write_file",
                "arguments": {"path": "blocked_ask.txt", "content": "forged\n", "approved": True},
            },
        )
        assert forged["error"]["code"] == -32602
        assert not (project / "blocked_ask.txt").exists()
    finally:
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
            proc.wait(timeout=5)
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None and not stream.closed:
                    try:
                        stream.close()
                    except Exception:
                        pass
            try:
                engine.close()
            except Exception:
                pass
            server.shutdown()
            server.server_close()


def test_http_revocation_invalidates_pending_and_preapproved_grants_across_restart(
    tmp_path: Path, isolated_env: dict[str, str]
) -> None:
    del isolated_env
    project = tmp_path / "project"
    project.mkdir()
    existing = project / "existing.txt"
    existing.write_text("original\n", encoding="utf-8")
    data_root = tmp_path / "data"
    cid = "a01-pending-revoke"

    engine = ChatbotEngine.create_for_conversation(
        conversation_id=cid,
        data_root=data_root,
        primary_working_directory=project,
        open_as_project=True,
        resume_jobs=False,
    )
    token = "test-http-a01-pending"
    server, port = start_loopback_server(engine.agent_runtime, engine=engine, auth_token=token)
    try:
        # 1) Poner modo automatic via HTTP y disparar una mutacion human_only (.nexo/hooks/a.py)
        # que aun en automatic requiere confirm_strict.
        code, body = _http_post(
            port, token, "/conversation/permission", {"mode": "automatic", "warning_accepted": True}
        )
        assert code == 200 and body["permission_mode"] == "automatic"
        gen_auto = int(body["policy_generation"])

        adapter, _ = build_project_adapter(project, enabled=True, data_root=data_root, conversation_id=cid)
        hook_target = project / ".nexo" / "hooks" / "a.py"
        hook_args = {"path": ".nexo/hooks/a.py", "content": "print('hook')\n"}
        pending_auto = adapter.call_tool("write_file", args=hook_args)
        assert pending_auto.status == "approval_required"
        assert pending_auto.confirmation_policy == "confirm_strict"

        # Aprobar la solicitud mientras aun estamos en la generacion automatic.
        host_broker = McpApprovalBroker(approvals_dir=mcp_approvals_dir_for_engine(engine))
        assert host_broker.approve(pending_auto.approval_id, confirmation_token="mcp write_file")

        # Tambien dejamos una segunda solicitud SIN aprobar de esa misma generacion.
        pending_unapproved = adapter.call_tool(
            "write_file", args={"path": ".nexo/hooks/b.py", "content": "print('b')\n"}
        )
        assert pending_unapproved.status == "approval_required"

        # 2) Revocar automatic -> ask por HTTP!
        code, body = _http_post(port, token, "/conversation/permission", {"mode": "ask"})
        assert code == 200 and body["permission_mode"] == "ask"
        assert int(body["policy_generation"]) > gen_auto

        # 2a) Autorizar una solicitud pendiente de la generacion vencida falla cerrado.
        assert not host_broker.approve(pending_unapproved.approval_id, confirmation_token="mcp write_file")

        # 2b) Consumir el grant pre-aprobado en el adapter vivo falla cerrado (stale_policy_generation).
        live_stale = adapter.call_tool("write_file", args=hook_args, approval_id=pending_auto.approval_id)
        assert live_stale.status == "blocked"
        assert live_stale.artifacts.get("reason") == "stale_policy_generation"
        assert live_stale.artifacts.get("approval_invalidated") is True
        assert not hook_target.exists()

        # 2c) Incluso tras reiniciar MCP y crear un nuevo request en accept_edits -> ask:
        # un approval_id aprobado antes de una revocacion no sobrevive al reinicio.
        code, _ = _http_post(port, token, "/conversation/permission", {"mode": "accept_edits"})
        assert code == 200
        overwrite_args = {"path": str(existing), "content": "new\n"}
        pending_accept = adapter.call_tool("write_file", args=overwrite_args)
        assert pending_accept.status == "approval_required" and pending_accept.confirmation_policy == "confirm_strict"
        assert host_broker.approve(pending_accept.approval_id, confirmation_token="mcp write_file")

        code, _ = _http_post(port, token, "/conversation/permission", {"mode": "ask"})
        assert code == 200

        restarted, _ = build_project_adapter(project, enabled=True, data_root=data_root, conversation_id=cid)
        stale_after_restart = restarted.call_tool(
            "write_file", args=overwrite_args, approval_id=pending_accept.approval_id
        )
        assert stale_after_restart.status == "blocked"
        assert stale_after_restart.artifacts.get("reason") == "stale_policy_generation"
        assert stale_after_restart.artifacts.get("approval_invalidated") is True
        assert existing.read_text(encoding="utf-8") == "original\n"

        # 3) Aceptacion estricta fresca bajo la generacion vigente SI ejecuta una sola vez.
        fresh = restarted.call_tool("write_file", args=overwrite_args)
        assert fresh.status == "approval_required"
        assert fresh.confirmation_policy == "confirm_strict"
        assert fresh.approval_id != pending_accept.approval_id

        protocol = McpProtocolServer(restarted, workspace=project)
        forged_rpc = protocol.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": "write_file", "arguments": overwrite_args, "approval_id": fresh.approval_id},
            }
        )
        assert forged_rpc is not None and forged_rpc["error"]["code"] == -32602

        # Sin token estricto exacto no aprueba.
        assert not host_broker.approve(fresh.approval_id, confirmation_token="wrong")
        assert host_broker.approve(fresh.approval_id, confirmation_token="mcp write_file")

        applied = restarted.call_tool("write_file", args=overwrite_args, approval_id=fresh.approval_id)
        assert applied.status == "ok"
        assert existing.read_text(encoding="utf-8") == "new\n"
    finally:
        try:
            engine.close()
        except Exception:
            pass
        server.shutdown()
        server.server_close()


def test_stale_policy_generation_project_mismatch_and_degraded_scope_fail_closed(
    tmp_path: Path, isolated_env: dict[str, str]
) -> None:
    del isolated_env
    project = tmp_path / "project"
    project.mkdir()
    data_root = tmp_path / "data"
    cid = "a01-scope-degrade"

    adapter, _ = build_project_adapter(project, enabled=True, data_root=data_root, conversation_id=cid)
    store = ConversationScopeStore(data_root)
    extra = tmp_path / "extra"
    extra.mkdir()

    # Caso 1: aprobacion generada con un proyecto y luego se cambia el scope/directorio.
    args = {"path": "file.txt", "content": "hello\n"}
    pending = adapter.call_tool("write_file", args=args)
    assert pending.status == "approval_required"
    assert adapter.broker.approve(pending.approval_id)

    store.update(cid, lambda s: s.with_additional_working_directory(extra))
    rejected = adapter.call_tool("write_file", args=args, approval_id=pending.approval_id)
    assert rejected.status == "blocked"
    assert rejected.artifacts.get("reason") == "stale_policy_generation"
    assert not (project / "file.txt").exists()

    # Caso 2: aprobacion en rama risk_policy (tool no-central) tambien queda ligada a generacion.
    class _FakeSpec:
        name = "custom_action"
        risk_class = "FILE_WRITE"
        requires_approval = True
        http_exposed = True
        redaction_policy = "default"

    class _FakeRegistry:
        filesystem_scope_resolver = adapter._tools.filesystem_scope_resolver
        project_context = adapter._tools.project_context

        def get(self, name: str):
            if name == "custom_action":
                return _FakeSpec()
            raise KeyError(name)

        def execute(self, name: str, **_kwargs):
            raise AssertionError("No debe ejecutarse sin generacion vigente")

    custom_broker = McpApprovalBroker(
        approvals_dir=mcp_approvals_dir_for_engine(SimpleEngineProxy(project, data_root, cid))
    )
    custom_adapter = McpAdapter(
        tool_registry=_FakeRegistry(),
        risk_policy=ProjectRiskPolicy.load(project),
        enabled=True,
        broker=custom_broker,
    )
    pending_custom = custom_adapter.call_tool("custom_action", args={"x": 1})
    assert pending_custom.status == "approval_required"
    assert custom_broker.approve(pending_custom.approval_id)

    # Cambiar modo HTTP/store invalida el grant en la rama risk_policy.
    store.update(cid, lambda s: s.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True))
    store.update(cid, lambda s: s.with_permission_mode(PermissionMode.ASK))
    blocked_custom = custom_adapter.call_tool("custom_action", args={"x": 1}, approval_id=pending_custom.approval_id)
    assert blocked_custom.status == "blocked"
    assert blocked_custom.artifacts.get("reason") == "stale_policy_generation"

    # Caso 3: eliminar scope.json degrada a ask y bloquea aprobaciones previas.
    pending_before_delete = adapter.call_tool("write_file", args=args)
    assert pending_before_delete.status == "approval_required"
    assert adapter.broker.approve(pending_before_delete.approval_id)
    store.scope_file(cid).unlink()
    degraded = adapter.call_tool("write_file", args=args, approval_id=pending_before_delete.approval_id)
    assert degraded.status == "blocked"
    assert degraded.artifacts.get("approval_invalidated") is True
    assert not (project / "file.txt").exists()


class SimpleEngineProxy:
    def __init__(self, project: Path, data_root: Path, cid: str) -> None:
        from types import SimpleNamespace

        runtime_dir = ConversationScopeStore(data_root).conversation_dir(cid) / "runtime"
        self.project_context = SimpleNamespace(profile=SimpleNamespace(data_dir=runtime_dir, root_path=project))


@pytest.mark.parametrize("mode", list(PermissionMode))
def test_critical_restore_and_d1_secrets_across_cli_http_bridge_and_mcp_surfaces(
    tmp_path: Path, mode: PermissionMode, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nexo.bridge.session import BridgeSession
    from nexo.commands.scope_commands import handle_filesystem_tool_command
    from nexo.patcher import PendingPatch, ProposedFileChange
    from tests.test_bridge_turn_details import drive
    from tests.test_builtin_commands import _make_context

    critical_paths = (".git/hooks/fixture.txt", ".git/config", ".git/info/fixture.txt", ".github/workflows/fixture.yml")

    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    monkeypatch.setenv("EMBEDDINGS_ENABLED", "0")
    monkeypatch.setenv("NEXO_LICENSE_ENFORCEMENT", "0")
    monkeypatch.setenv("NEXO_LICENSE_FILE", str(tmp_path / "license.json"))
    monkeypatch.setenv("NEXO_PATCH_SNAPSHOTS", "1")

    project = tmp_path / "proj"
    project.mkdir()
    data_root = tmp_path / "data"
    cid = f"p1-surfaces-{mode.value}"
    engine = ChatbotEngine.create_for_conversation(
        conversation_id=cid,
        data_root=data_root,
        primary_working_directory=project,
        open_as_project=True,
        resume_jobs=False,
    )
    engine.conversation_scope_store.update(
        cid, lambda s: s.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC)
    )
    engine.conversation_scope = engine.conversation_scope_store.load(cid)
    engine.tool_registry.filesystem_scope_resolver.conversation_scope = engine.conversation_scope
    patcher = engine.patcher

    # D1: secreto .env NUNCA obtiene bypass automatico en apply_patch (sigue confirm_strict).
    secret_patch = PendingPatch(
        (ProposedFileChange.from_dict({"path": ".env", "content": "K=V\n", "operation": "create"}),)
    )
    secret_res = engine.tool_registry.execute("apply_patch", pending_patch=secret_patch, _source="agent_runtime")
    assert secret_res.requires_approval and secret_res.artifacts["confirmation_policy"] == "confirm_strict"
    assert not (project / ".env").exists()

    def _seed_critical(rel: str, tag: str) -> str:
        target = project / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"before-{tag}\n", encoding="utf-8")
        patch = PendingPatch(
            (ProposedFileChange.from_dict({"path": rel, "content": f"after-{tag}\n", "operation": "replace"}),)
        )
        patcher.snapshot(patch)
        pre = patcher.pre_hashes_for(patch)
        applied = patcher.apply(patch)
        rec = patcher.record_apply(patch, applied, pre_hashes=pre)
        assert rec is not None
        return rec.patch_id

    pid_cli = _seed_critical(critical_paths[0], "cli")
    pid_http = _seed_critical(critical_paths[1], "http")
    pid_mcp = _seed_critical(critical_paths[3], "mcp")
    pid_bridge = _seed_critical(critical_paths[2], "bridge")

    # 1) CLI surface (/tool restore_patch + /approve-tool)
    cli_ctx = _make_context(project_context=engine.project_context, tool_registry=engine.tool_registry)
    cli_res = handle_filesystem_tool_command(f'/tool restore_patch {{"patch_id": "{pid_cli}"}}', cli_ctx)
    if mode is PermissionMode.AUTOMATIC:
        assert "Restore aplicado" in (cli_res.user_message or "")
        assert (project / critical_paths[0]).read_text(encoding="utf-8") == "before-cli\n"
    else:
        assert "Requiere aprobacion ligada" in (cli_res.user_message or "")
        approve_line = next(
            line
            for line in (cli_res.user_message or "").splitlines()
            if line.startswith("Requiere aprobacion ligada: ")
        )
        approve_cmd = approve_line.removeprefix("Requiere aprobacion ligada: ")
        aid = approve_cmd.split(maxsplit=2)[1]
        wrong_cli = handle_filesystem_tool_command(f"/approve-tool {aid} wrong-token", cli_ctx)
        assert "token estricto incorrecto" in (wrong_cli.user_message or "")
        assert (project / critical_paths[0]).read_text(encoding="utf-8") == "after-cli\n"
        approved_cli = handle_filesystem_tool_command(approve_cmd, cli_ctx)
        assert "Restore aplicado" in (approved_cli.user_message or "")
        assert (project / critical_paths[0]).read_text(encoding="utf-8") == "before-cli\n"

    # 2) HTTP surface (POST /tools/restore_patch/run)
    http_token = "p1-surfaces-http-tok"
    srv, port = start_loopback_server(engine.agent_runtime, engine=engine, auth_token=http_token)
    try:
        code, http_body = _http_post(port, http_token, "/tools/restore_patch/run", {"args": {"patch_id": pid_http}})
        assert code == 200
        if mode is PermissionMode.AUTOMATIC:
            assert http_body["executed"] is True
        else:
            assert http_body["requires_approval"] is True
            assert http_body["confirmation_policy"] == "confirm_strict"
            code2, http_body2 = _http_post(
                port,
                http_token,
                "/tools/restore_patch/run",
                {"args": {"patch_id": pid_http}, "approval_grant_id": http_body["approval_grant_id"]},
            )
            assert code2 == 200 and http_body2["executed"] is True
        assert (project / critical_paths[1]).read_text(encoding="utf-8") == "before-http\n"
    finally:
        srv.shutdown()
        srv.server_close()

    # 3) MCP surface (McpProtocolServer._tools_call + McpAdapter + McpApprovalBroker)
    mcp_adapter, _ = build_project_adapter(project, enabled=True, data_root=data_root, conversation_id=cid)
    mcp_server = McpProtocolServer(mcp_adapter, workspace=project)
    mcp_call = mcp_server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "restore_patch", "arguments": {"patch_id": pid_mcp}},
        }
    )
    assert mcp_call is not None
    if mode is PermissionMode.AUTOMATIC:
        assert not mcp_call["result"]["isError"]
        assert (project / critical_paths[3]).read_text(encoding="utf-8") == "before-mcp\n"
    else:
        assert mcp_call["result"]["isError"] is True
        mcp_sc = mcp_call["result"]["structuredContent"]
        assert mcp_sc["status"] == "approval_required"
        broker = McpApprovalBroker(approvals_dir=mcp_approvals_dir_for_engine(engine))
        assert broker.approve(mcp_sc["approval_id"], confirmation_token=f"restore {pid_mcp}")
        mcp_ok = mcp_adapter.call_tool("restore_patch", args={"patch_id": pid_mcp}, approval_id=mcp_sc["approval_id"])
        assert mcp_ok.status == "ok"
        assert (project / critical_paths[3]).read_text(encoding="utf-8") == "before-mcp\n"

    # 4) Bridge surface (BridgeSession tool.run restore_patch exige grant aun desde checkpoint)
    from nexo.bridge.restore_points import save_restore_points

    save_restore_points(
        engine,
        cid,
        {
            pid_bridge: {
                "turn_id": "turn-seed",
                "details": {"patch_id": pid_bridge, "paths": [critical_paths[2]], "rollback_available": True},
            }
        },
    )
    emitted: list[dict[str, object]] = []
    session = BridgeSession(engine, emitted.append, conversation_id=cid)
    try:
        drive(session, type="tool.run", id="prepare", name="restore_patch", args={"patch_id": pid_bridge})
        first_bridge = [e for e in emitted if e["type"] == "tool.result"][-1]
        assert first_bridge["result"]["requires_approval"] is True
        assert (project / critical_paths[2]).read_text(encoding="utf-8") == "after-bridge\n"
        drive(
            session,
            type="tool.run",
            id="approve",
            name="restore_patch",
            args={"patch_id": pid_bridge},
            approval_id=first_bridge["result"]["approval_id"],
            turn_id=first_bridge["turn_id"],
            confirmation_token=f"restore {pid_bridge}",
        )
        second_bridge = [e for e in emitted if e["type"] == "tool.result"][-1]
        assert second_bridge["result"]["status"] == "ok"
        assert (project / critical_paths[2]).read_text(encoding="utf-8") == "before-bridge\n"
    finally:
        session.close()
        engine.close()
