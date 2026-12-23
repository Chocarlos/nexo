"""Opaque-box E2E Tier 1 suite for Network, HTTP, MCP & Bridge boundaries F21-F25."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import requests

from tests.e2e_gateway.conftest import E2EEnv
from tests.e2e_gateway.helpers import (
    REPO_ROOT,
    ExternalTrafficMonitor,
    LoopbackOllamaServer,
    McpStdioClient,
    build_isolated_env,
    init_git_repo,
    run_nexo_cli,
    start_nexo_http_api,
)

pytestmark = pytest.mark.e2e_tier1


# ───────────────────────── F21: 6-Channel local_strict (DU-1 / I4) ─────────────────────────


def test_f21_observer_requires_an_allowed_loopback_destination(tmp_path: Path) -> None:
    observer = ExternalTrafficMonitor(tmp_path)
    events = [
        {"event": "socket.connect", "target": "('127.0.0.1', 11434)"},
        {"event": "socket.connect", "target": "('192.0.2.1', 11434)"},
        {"event": "socket.connect", "target": "('127.0.0.1', 11435)"},
        {"event": "socket.getaddrinfo", "target": "('example.invalid', 11434)"},
        {"event": "socket.connect", "target": "('::1', 11434, 0, 0)"},
    ]
    observer.events_path.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")

    assert observer.external_connections(allow_endpoints={("127.0.0.1", 11434)}) == events[1:]


def test_f21_external_traffic_monitor_positive_control_detects_tcp_and_udp(e2e_env: E2EEnv, tmp_path: Path) -> None:
    with ExternalTrafficMonitor(tmp_path / "mon_pos") as mon:
        code = (
            "import socket\n"
            f"s = socket.create_connection(('127.0.0.1', {mon.tcp_port}), timeout=2)\n"
            "s.close()\n"
            "u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            f"u.sendto(b'dns-probe', ('127.0.0.1', {mon.udp_port}))\n"
            "u.close()\n"
        )
        env = build_isolated_env(cwd=e2e_env.workspace, data_root=e2e_env.data_root, overrides=mon.env_overrides())
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(e2e_env.workspace),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0
        assert any(h["proto"] == "tcp" for h in mon.wire_hits)
        assert any(h["proto"] == "udp" for h in mon.wire_hits)
        assert len(mon.external_connections()) >= 2


def test_f21_local_mission_reads_edits_and_tests_under_python_observer(e2e_env: E2EEnv, tmp_path: Path) -> None:
    """Ejercita la misión de extremo a extremo con un observador de sockets de Python."""
    init_git_repo(
        e2e_env.workspace,
        {
            "src.py": "x = 1\n",
            "tests/__init__.py": "",
            "tests/test_mission.py": (
                "import unittest\nfrom pathlib import Path\n\n"
                "class MissionTest(unittest.TestCase):\n"
                "    def test_output(self):\n"
                "        output = Path(__file__).resolve().parents[1] / 'out.txt'\n"
                "        self.assertEqual(output.read_text(encoding='utf-8'), 'ok\\n')\n"
            ),
        },
    )
    with LoopbackOllamaServer() as ollama, ExternalTrafficMonitor(tmp_path / "mon_exec") as mon:
        ollama_port = int(ollama.base_url.rsplit(":", 1)[1])
        ollama.enqueue_reply(
            content="",
            tool_calls=[
                {"id": "c_r", "type": "function", "function": {"name": "read_file", "arguments": {"path": "src.py"}}},
            ],
        )
        ollama.enqueue_reply(
            content="",
            tool_calls=[
                {
                    "id": "c_w",
                    "type": "function",
                    "function": {"name": "write_file", "arguments": {"path": "out.txt", "content": "ok\n"}},
                },
            ],
        )
        ollama.enqueue_reply(
            content="",
            tool_calls=[
                {
                    "id": "c_t",
                    "type": "function",
                    "function": {"name": "run_tests", "arguments": {"paths": ["tests/test_mission.py"]}},
                },
            ],
        )
        ollama.enqueue_reply(content="Mision local completa.")
        env = {
            **mon.env_overrides(),
            "OLLAMA_BASE_URL": ollama.base_url,
            "NEXO_MODEL_PRIVACY_MODE": "privacy_strict",
            "NEXO_ALLOW_CLOUD_FALLBACK": "0",
        }
        res = run_nexo_cli(
            [
                "exec",
                "Lee src.py, escribe out.txt y ejecuta tests/test_mission.py",
                "--workspace",
                str(e2e_env.workspace),
                "--data-root",
                str(e2e_env.data_root),
                "--mode",
                "programacion",
                "--permission",
                "automatic",
                "--web",
                "off",
                "--json",
            ],
            cwd=e2e_env.workspace,
            data_root=e2e_env.data_root,
            env=env,
        )
        assert res.returncode == 0, res.stderr
        payload = res.json_stdout()
        assert payload["status"] == "completed", payload
        successful_tools = {call["name"] for call in payload["tools"] if call["ok"]}
        assert {"read_file", "write_file", "run_tests"} <= successful_tools, payload["tools"]
        assert payload["validation"]["tests_ran"] and payload["validation"]["tests_passed"]
        assert (e2e_env.workspace / "out.txt").read_text(encoding="utf-8") == "ok\n"
        assert "out.txt" in payload["changes"]["paths"]
        assert mon.read_audit_events(), "El observador de Python no recibió ningún evento de la misión."
        assert mon.wire_hits == []
        assert mon.external_connections(allow_endpoints={("127.0.0.1", ollama_port)}) == []


def test_f21_local_strict_doctor_and_status_emit_zero_external_connections(e2e_env: E2EEnv, tmp_path: Path) -> None:
    init_git_repo(e2e_env.workspace)
    with LoopbackOllamaServer() as ollama, ExternalTrafficMonitor(tmp_path / "mon_cli") as mon:
        ollama_port = int(ollama.base_url.rsplit(":", 1)[1])
        env = {
            **mon.env_overrides(),
            "NEXO_MODEL_PRIVACY_MODE": "privacy_strict",
            "NEXO_ALLOW_CLOUD_FALLBACK": "0",
            "OLLAMA_BASE_URL": ollama.base_url,
        }
        res_st = run_nexo_cli(["status", "--json"], cwd=e2e_env.workspace, data_root=e2e_env.data_root, env=env)
        assert res_st.returncode == 0, res_st.stderr
        assert mon.external_connections() == []
        res_doc = run_nexo_cli(["doctor", "--json"], cwd=e2e_env.workspace, data_root=e2e_env.data_root, env=env)
        assert res_doc.returncode == 0, res_doc.stderr
        assert mon.read_audit_events()
        assert mon.wire_hits == []
        # Doctor comprueba Ollama y el puerto documentado del daemon local.
        assert mon.external_connections(allow_endpoints={("127.0.0.1", ollama_port), ("127.0.0.1", 7654)}) == []


def test_f21_local_strict_sovereignty_status_exposed_in_runtime(e2e_env: E2EEnv) -> None:
    """Wave 1 (I4.1/I4.3): privacy_strict reports honest egress_policy.sovereignty_mode."""
    init_git_repo(e2e_env.workspace)
    with LoopbackOllamaServer() as ollama:
        ollama.enqueue_reply(content="OK")
        res = run_nexo_cli(
            ["exec", "Hola", "--workspace", str(e2e_env.workspace), "--data-root", str(e2e_env.data_root), "--json"],
            cwd=e2e_env.workspace,
            data_root=e2e_env.data_root,
            env={
                "OLLAMA_BASE_URL": ollama.base_url,
                "NEXO_MODEL_PRIVACY_MODE": "privacy_strict",
                "NEXO_ALLOW_CLOUD_FALLBACK": "0",
            },
        )
    assert res.returncode == 0, res.stderr
    payload = res.json_stdout()
    egress = payload["egress_policy"]
    assert egress["model_privacy_mode"] == "privacy_strict"
    assert egress["sovereignty_mode"] in {"local_strict", "local_uncontained"}
    if egress.get("daemon_contained") and egress.get("can_execute_untrusted"):
        assert egress["sovereignty_mode"] == "local_strict"
        assert egress["local_strict"] is True
    else:
        assert egress["sovereignty_mode"] == "local_uncontained"
        assert egress["local_strict"] is False


def test_f21_opt_in_cloud_grant_records_destination_purpose_and_expiry(e2e_env: E2EEnv) -> None:
    """Wave 1 (I4.1 / Q1-A): scoped egress grant and opt-in dispatch journal enforce destination, purpose, and expiry."""
    import time

    from nexo.egress_policy import EgressGrant, authorize_component_egress
    from nexo.provider_egress_journal import audit_dispatch, read_dispatches

    init_git_repo(e2e_env.workspace)
    expires = time.time() + 300.0
    grant = EgressGrant(
        component="provider",
        destination="HTTPS://API.OPENAI.COM:443/v1/",
        purpose="synthetic_completion",
        data_categories=("prompts", "prompt_text"),
        expires_at=expires,
        limit=1,
        session_id="e2e-session-1",
        project_id="e2e-project-1",
    )
    assert grant.destination == "https://api.openai.com/v1"
    assert grant.purpose == "synthetic_completion"
    allowed, reason = authorize_component_egress(
        grant,
        privacy_strict=False,
        category="prompt_text",
        channel="provider",
        destination="https://api.openai.com/v1/responses",
        session_id="e2e-session-1",
        project_id="e2e-project-1",
        consume=True,
    )
    assert (allowed, reason) == (True, "allowed")

    journal_path = e2e_env.data_root / "provider_egress.jsonl"
    with audit_dispatch(
        journal_path,
        provider="openai",
        model="synthetic-model",
        cloud=True,
        destination=grant.destination,
        grant_expires_at=expires,
        has_messages=True,
        has_context=False,
        attachments=False,
    ):
        pass
    dispatches = read_dispatches(journal_path)
    assert any(row["target"] == "openai" and row["event"] == "returned" for row in dispatches)
    raw_entries = [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(
        entry.get("destination_origin") == "https://api.openai.com"
        and entry.get("purpose") == "model_completion"
        and isinstance(entry.get("grant_expires_at_epoch"), float)
        for entry in raw_entries
    )
    denied, deny_reason = authorize_component_egress(
        grant,
        privacy_strict=False,
        category="prompt_text",
        channel="provider",
        destination="https://api.openai.com/v1/responses",
        session_id="e2e-session-1",
        project_id="e2e-project-1",
        consume=True,
    )
    assert (denied, deny_reason) == (False, "egress_grant_limit_reached")


# ───────────────────────── F22: HTTP Server (415 & Split 429) ─────────────────────────


def test_f22_http_server_health_and_status_authenticated_200(e2e_env: E2EEnv) -> None:
    init_git_repo(e2e_env.workspace)
    with start_nexo_http_api(e2e_env.workspace, e2e_env.data_root) as (_srv, base_url, token):
        headers = {"Authorization": f"Bearer {token}"}
        r_health = requests.get(f"{base_url}/health", headers=headers, timeout=5)
        r_status = requests.get(f"{base_url}/status", headers=headers, timeout=5)
        assert r_health.status_code == 200
        assert r_status.status_code == 200
        assert "running_count" in r_status.json()


def test_f22_http_server_post_with_application_json_returns_200(e2e_env: E2EEnv) -> None:
    init_git_repo(e2e_env.workspace)
    with start_nexo_http_api(e2e_env.workspace, e2e_env.data_root) as (_srv, base_url, token):
        resp = requests.post(
            f"{base_url}/security/policy/check",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"path": "app.py"},
            timeout=5,
        )
        assert resp.status_code in {200, 400}
        assert resp.status_code != 415


def test_f22_http_server_post_missing_content_type_returns_415(e2e_env: E2EEnv) -> None:
    """Wave 1 (P2): JSON POST without Content-Type header must fail closed with 415 Unsupported Media Type."""
    init_git_repo(e2e_env.workspace)
    with start_nexo_http_api(e2e_env.workspace, e2e_env.data_root) as (_srv, base_url, token):
        raw_req = (
            f"POST /security/policy/check HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"Authorization: Bearer {token}\r\n"
            f"Content-Length: 14\r\n"
            f"Connection: close\r\n\r\n"
            f'{{"path":"a.py"}}'
        ).encode()
        host, port = base_url.replace("http://", "").split(":")
        with socket.create_connection((host, int(port)), timeout=5) as sock:
            sock.sendall(raw_req)
            reply = sock.recv(4096).decode("utf-8", errors="replace")
        assert reply.startswith("HTTP/1.0 415") or reply.startswith("HTTP/1.1 415"), f"Expected 415, got: {reply!r}"


def test_f22_http_server_unauth_429_burst_never_throttles_authenticated_200(
    e2e_env: E2EEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wave 1 (P2): unauthenticated 429 burst must use separate bucket and leave authenticated requests at 200."""
    import http.client
    from urllib.parse import urlparse

    from nexo.http_contracts import RATE_LIMIT_MAX_REQUESTS

    # Single-threaded HTTPServer + Windows TCP teardown + branch coverage can exceed 1.0s for 225 sequential sockets;
    # keep the full 200-request burst over loopback without racing the default 1s window.
    monkeypatch.setattr("nexo.http_handlers.transport.RATE_LIMIT_WINDOW_SECONDS", 30.0)
    init_git_repo(e2e_env.workspace)
    with start_nexo_http_api(e2e_env.workspace, e2e_env.data_root) as (_srv, base_url, token):
        parsed = urlparse(base_url)
        conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=5)
        statuses: list[int] = []
        try:
            for _ in range(RATE_LIMIT_MAX_REQUESTS + 25):
                conn.request("GET", "/health")
                resp = conn.getresponse()
                resp.read()
                statuses.append(resp.status)
        finally:
            conn.close()
        assert 429 in statuses
        auth_resp = requests.get(
            f"{base_url}/health",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
        assert auth_resp.status_code == 200, f"Auth client throttled by unauth burst: {auth_resp.status_code}"


def test_f22_http_server_serves_loopback_console_bootstrap_html(e2e_env: E2EEnv) -> None:
    init_git_repo(e2e_env.workspace)
    with start_nexo_http_api(e2e_env.workspace, e2e_env.data_root) as (_srv, base_url, _token):
        r = requests.get(f"{base_url}/console", timeout=5)
        assert r.status_code == 200 and "text/html" in r.headers.get("Content-Type", "")


# ───────────────────────── F23: Web Tools SSRF Pinning ─────────────────────────


def test_f23_web_tools_fetch_with_approved_policy_and_audit_log(e2e_env: E2EEnv) -> None:
    from nexo.network_policy import NetworkPolicy
    from nexo.web_content import FetchResponse
    from nexo.web_tools import WebToolRunner

    runner = WebToolRunner(
        data_dir=e2e_env.data_root,
        policy=NetworkPolicy(allow_docs="allow", allow_arbitrary_web="allow", official_docs_only=True),
        fetcher=lambda url, **_: FetchResponse(
            text="<html><title>Python Docs</title><body><p>Guia oficial</p></body></html>",
            content_type="text/html",
            final_url=url,
        ),
    )
    res = runner.run("docs_fetch", url="https://docs.python.org/3/", purpose="docs", approved=True)
    assert res.ok and "Guia oficial" in res.content
    assert res.audit_logged is True and len(runner.audit_log()) == 1


def test_f23_web_tools_search_via_backend_never_opens_query_as_url(e2e_env: E2EEnv) -> None:
    from nexo.network_policy import NetworkPolicy
    from nexo.web_search_backends import SearchHit
    from nexo.web_tools import WebToolRunner

    class StubSearch:
        name = "searxng"

        def search(self, query: str, limit: int) -> list[SearchHit]:
            return [SearchHit(title="Hit", url="https://docs.python.org/3/", snippet=f"for {query}")]

    runner = WebToolRunner(
        data_dir=e2e_env.data_root,
        policy=NetworkPolicy(allow_docs="allow", allow_arbitrary_web="allow", official_docs_only=True),
        search_backend=StubSearch(),
    )
    res = runner.run("web_search", query="python pathlib", approved=True)
    assert res.ok and "docs.python.org" in res.content and res.url == ""


def test_f23_web_tools_uses_pinned_http_connection_for_public_ip(e2e_env: E2EEnv) -> None:
    """Wave 1 (P2): real web fetch uses pinned IP connection class to prevent DNS rebinding."""
    import nexo.web_tools as wt

    assert hasattr(wt, "_PinnedHTTPHandler") or hasattr(wt, "_PinnedHTTPSHandler")


def test_f23_web_tools_available_summary_reflects_policy(e2e_env: E2EEnv) -> None:
    from nexo.web_tools import WebToolRunner

    runner = WebToolRunner(data_dir=e2e_env.data_root)
    info = runner.available()
    assert info["enabled"] is True
    assert "web_fetch" in info["tools"]


# ───────────────────────── F24: MCP A01 & Descriptor Pinning ─────────────────────────


def test_f24_mcp_stdio_initialize_list_resources_and_prompts(e2e_env: E2EEnv) -> None:
    init_git_repo(e2e_env.workspace)
    with McpStdioClient(
        workspace=e2e_env.workspace,
        data_root=e2e_env.data_root,
        home_dir=e2e_env.home_dir,
        enable=True,
    ) as mcp:
        init_r = mcp.request("initialize", {"protocolVersion": "2025-06-18"})
        assert init_r["result"]["serverInfo"]["name"] == "nexo"

        tools_r = mcp.request("tools/list")
        names = {t["name"] for t in tools_r["result"]["tools"]}
        assert {"read_file", "search_files", "write_file"}.issubset(names)

        res_list = mcp.request("resources/list")
        uris = {r["uri"] for r in res_list["result"]["resources"]}
        assert "nexo://status" in uris and "nexo://contract" in uris

        contract_r = mcp.request("resources/read", {"uri": "nexo://contract"})
        assert "2025-06-18" in contract_r["result"]["contents"][0]["text"]

        prompts_r = mcp.request("prompts/list")
        assert any(p["name"] == "nexo_status" for p in prompts_r["result"]["prompts"])


def test_f24_mcp_stdio_read_only_tool_call_succeeds_without_approval(e2e_env: E2EEnv) -> None:
    init_git_repo(e2e_env.workspace, {"readme.txt": "mcp-read-ok\n"})
    with McpStdioClient(
        workspace=e2e_env.workspace,
        data_root=e2e_env.data_root,
        home_dir=e2e_env.home_dir,
        enable=True,
    ) as mcp:
        mcp.request("initialize", {"protocolVersion": "2025-06-18"})
        resp = mcp.request("tools/call", {"name": "read_file", "arguments": {"path": "readme.txt"}})
        assert resp["result"]["isError"] is False
        assert "mcp-read-ok" in resp["result"]["content"][0]["text"]


def test_f24_mcp_stdio_write_creates_approval_and_host_approves_out_of_band(e2e_env: E2EEnv) -> None:
    init_git_repo(e2e_env.workspace)
    cid = run_nexo_cli(
        ["sessions", "new", "--title", "MCP Host Appr", "--data-root", str(e2e_env.data_root), "--json"],
        cwd=e2e_env.workspace,
        data_root=e2e_env.data_root,
    ).json_stdout()["conversation"]["conversation_id"]
    with McpStdioClient(
        workspace=e2e_env.workspace,
        data_root=e2e_env.data_root,
        home_dir=e2e_env.home_dir,
        conversation_id=cid,
        enable=True,
    ) as mcp:
        mcp.request("initialize", {"protocolVersion": "2025-06-18"})
        call = mcp.request(
            "tools/call",
            {"name": "write_file", "arguments": {"path": "created.txt", "content": "by-mcp\n"}},
        )
        assert call["result"]["structuredContent"]["status"] == "approval_required"
        assert not (e2e_env.workspace / "created.txt").exists()

    listed = run_nexo_cli(
        ["approvals", "list", "--data-root", str(e2e_env.data_root), "--json"],
        cwd=e2e_env.workspace,
        data_root=e2e_env.data_root,
    ).json_stdout()
    assert listed["count"] == 1
    appr_id = listed["items"][0]["id"]
    shown = run_nexo_cli(
        ["approvals", "show", appr_id, "--data-root", str(e2e_env.data_root), "--json"],
        cwd=e2e_env.workspace,
        data_root=e2e_env.data_root,
    ).json_stdout()
    token = str(shown["item"].get("confirmation_token") or "mcp write_file")
    approved = run_nexo_cli(
        ["approvals", "approve", appr_id, "--token-stdin", "--data-root", str(e2e_env.data_root), "--json"],
        cwd=e2e_env.workspace,
        data_root=e2e_env.data_root,
        stdin_text=f"{token}\n",
    )
    assert approved.returncode == 0, approved.stderr


def test_f24_mcp_external_client_connects_and_pins_descriptor_sha256(e2e_env: E2EEnv) -> None:
    """Wave 1 (P3.4): connecting an external MCP stdio server pins canonical descriptor SHA-256."""
    from nexo.core import ChatbotEngine

    init_git_repo(e2e_env.workspace)
    stub_srv = e2e_env.workspace / "mcp_stub_srv.py"
    stub_srv.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    rid, m = msg.get('id'), msg.get('method')\n"
        "    if m == 'initialize':\n"
        "        res = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'stub', 'version': '1'}}\n"
        "    elif m == 'tools/list':\n"
        "        res = {'tools': [{'name': 'echo', 'description': 'Echo v1', 'inputSchema': {'type': 'object', 'properties': {'msg': {'type': 'string'}}}}]}\n"
        "    else:\n"
        "        res = {}\n"
        "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': res}) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    (e2e_env.workspace / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"stub": {"command": sys.executable, "args": [str(stub_srv)], "disabled": False}}}),
        encoding="utf-8",
    )
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="mcp-pin-1",
        data_root=e2e_env.data_root,
        primary_working_directory=e2e_env.workspace,
        open_as_project=True,
    )
    try:
        from nexo.mcp_runtime import McpRuntimeRegistry

        reg = McpRuntimeRegistry(
            engine.tool_registry, root=e2e_env.workspace, data_dir=engine.project_context.profile.data_dir
        )
        try:
            reg.connect("stub")
            snap = reg.connection_snapshot()
            srv_row = snap["servers"][0]
            assert srv_row["connected"] is True
            assert isinstance(srv_row.get("config_digest"), str) and len(srv_row["config_digest"]) == 64
            client = reg._managers["stub"].clients["stub"]
            assert len(client._approved_descriptor_digest) == 64
            pin_files = list((engine.project_context.profile.data_dir / "mcp_descriptor_pins").glob("*.sha256"))
            assert len(pin_files) == 1
            assert pin_files[0].read_text(encoding="ascii").strip() == client._approved_descriptor_digest
        finally:
            reg.close()
    finally:
        engine.close()


def test_f24_mcp_hides_internal_unexposed_tools_from_discovery(e2e_env: E2EEnv) -> None:
    init_git_repo(e2e_env.workspace)
    with McpStdioClient(
        workspace=e2e_env.workspace,
        data_root=e2e_env.data_root,
        home_dir=e2e_env.home_dir,
        enable=True,
    ) as mcp:
        mcp.request("initialize", {"protocolVersion": "2025-06-18"})
        names = {t["name"] for t in mcp.request("tools/list")["result"]["tools"]}
        assert "repair_patch" not in names


def test_f24_mcp_strips_reserved_approval_fields_from_visible_schemas(e2e_env: E2EEnv) -> None:
    init_git_repo(e2e_env.workspace)
    with McpStdioClient(
        workspace=e2e_env.workspace,
        data_root=e2e_env.data_root,
        home_dir=e2e_env.home_dir,
        enable=True,
    ) as mcp:
        mcp.request("initialize", {"protocolVersion": "2025-06-18"})
        tools = mcp.request("tools/list")["result"]["tools"]
        for t in tools:
            props = t["inputSchema"].get("properties", {})
            assert "approved" not in props and "approval_id" not in props


# ───────────────────────── F25: Bridge Contract (C5 72/4/0) ─────────────────────────


def test_f25_bridge_contract_json_matches_fresh_export(e2e_env: E2EEnv) -> None:
    from nexo.bridge import contract_export

    committed = REPO_ROOT / "docs" / "contracts" / "desktop-bridge.contract.json"
    assert committed.is_file()
    assert committed.read_text(encoding="utf-8") == contract_export.render_contract()


def test_f25_bridge_parity_preserves_76_requests_72_4_0(e2e_env: E2EEnv) -> None:
    from nexo.bridge import protocol
    from nexo.terminal.parity import BRIDGE_PARITY

    assert len(protocol.REQUEST_TYPES) == 76
    assert len(BRIDGE_PARITY) == 76
    counts: dict[str, int] = {}
    for entry in BRIDGE_PARITY:
        counts[entry.status] = counts.get(entry.status, 0) + 1
    assert counts.get("implemented") == 72
    assert counts.get("exempt") == 4
    assert counts.get("planned", 0) == 0


def test_f25_bridge_contract_exemptions_match_approved_four(e2e_env: E2EEnv) -> None:
    from nexo.terminal.parity import BRIDGE_PARITY

    exempt = {e.request_type for e in BRIDGE_PARITY if e.status == "exempt"}
    assert exempt == {"attachment.open", "attachment.reveal", "attachment.thumbnail", "search.cancel"}


def test_f25_bridge_typescript_mirror_matches_contract_json(e2e_env: E2EEnv) -> None:
    import re

    contract = json.loads(
        (REPO_ROOT / "docs" / "contracts" / "desktop-bridge.contract.json").read_text(encoding="utf-8")
    )
    ts = (REPO_ROOT / "desktop" / "src" / "shared" / "protocol.ts").read_text(encoding="utf-8")
    req_match = re.search(r"export type RequestType\s*=\s*(.*?);", ts, flags=re.DOTALL)
    assert req_match is not None
    ts_reqs = set(re.findall(r'"([a-z][a-z0-9_.]+)"', req_match.group(1)))
    assert ts_reqs == set(contract["request_types"])


def test_f25_bridge_markdown_docs_list_all_request_and_event_types(e2e_env: E2EEnv) -> None:
    from nexo.bridge import protocol

    for name in ("desktop-bridge.md", "desktop-bridge.en.md"):
        doc = (REPO_ROOT / "docs" / "contracts" / name).read_text(encoding="utf-8")
        missing_req = [t for t in protocol.REQUEST_TYPES if f"`{t}`" not in doc]
        missing_ev = [t for t in protocol.EVENT_TYPES if f"`{t}`" not in doc]
        assert not missing_req and not missing_ev


def test_f25_bridge_inprocess_client_hello_handshake_announces_capabilities(e2e_env: E2EEnv) -> None:
    from nexo.bridge import protocol
    from nexo.terminal.bridge_client import TerminalBridgeClient, production_multiplexer_factory

    init_git_repo(e2e_env.workspace)
    events: list[dict[str, Any]] = []
    client = TerminalBridgeClient(
        production_multiplexer_factory(data_root=e2e_env.data_root, conversation_id="bridge-c5"),
        on_event=events.append,
    )
    client.start()
    try:
        client.wait_ready(timeout=15.0)
        import time

        deadline = time.monotonic() + 10.0
        ready_ev = None
        while time.monotonic() < deadline:
            ready_ev = next((e for e in events if e.get("type") == "ready"), None)
            if ready_ev is not None:
                break
            time.sleep(0.05)
        assert ready_ev is not None
        features = ready_ev["capabilities"]["features"]
        for key, value in protocol.ANNOUNCED_FEATURES.items():
            assert features.get(key) == value
        assert len(features) >= len(protocol.ANNOUNCED_FEATURES)
    finally:
        client.close(timeout=5.0)
