"""Tests unitarios y de frontera I4 / Q1-A para politica de egreso en los 6 canales."""

from __future__ import annotations

import http.server
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from nexo.bridge.handlers import RequestContext
from nexo.bridge.handlers.model_management import _download as model_download
from nexo.bridge.handlers.release_channel import _check as release_check
from nexo.bridge.handlers.release_channel import _download as release_download
from nexo.bridge.handlers.release_channel import _Refused
from nexo.cli_status import read_status
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.commands.shared import safe_ollama_status
from nexo.doctor import OK, WARN, DoctorRunner
from nexo.egress_policy import (
    EGRESS_CHANNELS,
    EgressGrant,
    assess_egress_posture,
    authorize_component_egress,
)
from nexo.execution_isolation import ExecutionIsolation
from nexo.git_workflow import CloudGitHubProvider, GitRemoteError, PullRequestDraft
from nexo.hooks import HookRegistry, HookRunner
from nexo.mcp_client import McpClient, McpClientError, McpServerConfig
from nexo.risk_policy import ProjectRiskPolicy
from nexo.tool_web_specs import WebToolsService
from nexo.updater import GitHubReleaseChannel, ReleaseOffer
from nexo.web_search_backends import SearchBackendError, http_get_json, resolve_search_backend


def _iso_ready() -> ExecutionIsolation:
    return ExecutionIsolation(
        kind="wsl2",
        fs_isolated=True,
        net_isolated=True,
        proc_limited=True,
        provider="wsl2",
        available=True,
        executable="wsl.exe",
        wrapper_ready=True,
    )


def _iso_none() -> ExecutionIsolation:
    return ExecutionIsolation(kind="none", fs_isolated=False, net_isolated=False, proc_limited=False)


# ---------------------------------------------------------------------------
# EgressGrant + assess_egress_posture (Q1-A / DU-1)
# ---------------------------------------------------------------------------


def test_egress_grant_enforces_expiry_limit_categories_and_enforceability() -> None:
    now = 1_000_000.0
    grant = EgressGrant(
        component="provider",
        destination="https://api.openai.com",
        purpose="consulta controlada",
        data_categories=("prompts", "code_snippets"),
        expires_at=now + 60,
        limit=2,
        used=1,
        enforceable=True,
    )
    assert authorize_component_egress(grant, privacy_strict=False, category="code_snippets", now=now) == (
        True,
        "allowed",
    )
    assert authorize_component_egress(grant, privacy_strict=True, category="prompts", now=now) == (
        False,
        "blocked_by_privacy_strict",
    )
    assert authorize_component_egress(grant, privacy_strict=False, category="prompts", now=now + 61) == (
        False,
        "egress_grant_expired",
    )
    exhausted = EgressGrant(
        component="provider",
        destination="https://api.openai.com",
        purpose="consulta controlada",
        data_categories=("prompts",),
        expires_at=now + 60,
        limit=1,
        used=1,
    )
    assert authorize_component_egress(exhausted, privacy_strict=False, category="prompts", now=now) == (
        False,
        "egress_grant_limit_reached",
    )

    unenforceable = EgressGrant(
        component="mcp",
        destination="api.example.com",
        purpose="metadata sin contexto",
        data_categories=("prompts", "code_snippets"),
        expires_at=now + 60,
        enforceable=False,
    )
    assert not unenforceable.can_carry_project_context()
    assert authorize_component_egress(unenforceable, privacy_strict=False, category="code_snippets", now=now) == (
        False,
        "unenforceable_component_project_context_denied",
    )
    assert authorize_component_egress(unenforceable, privacy_strict=False, category="prompts", now=now) == (
        True,
        "allowed",
    )


def test_egress_grant_rejects_invalid_inputs() -> None:
    future = time.time() + 60
    with pytest.raises(ValueError):
        EgressGrant(
            component=" ",
            destination="https://api.openai.com",
            purpose="ok",
            data_categories=("prompts",),
            expires_at=future,
        )
    with pytest.raises(ValueError):
        EgressGrant(destination="https://api.openai.com", purpose="", data_categories=("prompts",), expires_at=future)
    with pytest.raises(ValueError):
        EgressGrant(
            destination="https://api.openai.com", purpose="ok", data_categories=("unknown_cat",), expires_at=future
        )
    with pytest.raises(ValueError):
        EgressGrant(destination="bad dest", purpose="ok", data_categories=("prompts",), expires_at=future)
    iso_grant = EgressGrant(
        destination="api.openai.com",
        purpose="completion",
        data_categories=("prompt_text",),
        expires_at="2027-01-01T00:00:00Z",
    )
    assert iso_grant.component == "cloud" and not iso_grant.is_expired(now=1_000_000.0)


def test_assess_egress_posture_is_honest_across_all_6_channels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEXO_SANDBOX_HOST_ON_APPROVAL", raising=False)
    strict_ready = assess_egress_posture(
        privacy_mode="privacy_strict",
        allow_cloud_fallback=True,
        web_access="todo",
        isolation=_iso_ready(),
    )
    assert strict_ready.sovereignty_mode == "local_strict"
    assert strict_ready.local_strict is True
    assert set(strict_ready.channels) == set(EGRESS_CHANNELS)
    assert all(ch.contained and not ch.egress_possible for ch in strict_ready.channels.values())

    strict_no_net = assess_egress_posture(privacy_mode="privacy_strict", isolation=_iso_none())
    assert strict_no_net.sovereignty_mode == "local_uncontained"
    assert strict_no_net.local_strict is False
    assert strict_no_net.channels["subprocesses"].status == "uncontained"

    strict_host_bypass = assess_egress_posture(
        privacy_mode="privacy_strict",
        isolation=_iso_ready(),
        host_on_approval=True,
    )
    assert strict_host_bypass.sovereignty_mode == "local_uncontained"
    assert strict_host_bypass.local_strict is False

    local_default = assess_egress_posture(privacy_mode="local_first", isolation=_iso_none())
    assert local_default.sovereignty_mode == "local_first"

    opt_in = assess_egress_posture(privacy_mode="local_first", allow_cloud_fallback=True, isolation=_iso_none())
    assert opt_in.sovereignty_mode == "egress_opt_in"


# ---------------------------------------------------------------------------
# Canal 1: Provider / Ollama status & model download
# ---------------------------------------------------------------------------


def _request_context() -> RequestContext:
    return RequestContext(
        request_type="test.action",
        conversation_id="conv-1",
        request_id="req-1",
        emit=lambda _ev: None,
        scope=lambda: MagicMock(),
        session=lambda: SimpleNamespace(_closed=False),  # type: ignore[return-value,arg-type]
    )


def test_model_download_passes_loopback_proxies_without_redirects() -> None:
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    mock_resp.iter_content.return_value = [b'{"status":"success"}\n']
    provider = MagicMock(endpoints=["http://127.0.0.1:11434"])
    profile = SimpleNamespace(provider="ollama", base_url="http://127.0.0.1:11434")
    ctx = _request_context()

    with patch("nexo.bridge.handlers.model_management.requests.post", return_value=mock_resp) as post:
        out = model_download(ctx, provider, profile, "llama3")

    assert out == {"model": "llama3", "downloaded": True}
    assert post.call_args.kwargs["proxies"] == {"no_proxy": "*"}
    assert post.call_args.kwargs["allow_redirects"] is False


def test_ollama_and_cloud_status_honor_privacy_strict_and_loopback_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "privacy_strict")
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://remote-ollama.example:11434")
    called = False

    def fail_get(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("network must not be called")

    msg = safe_ollama_status(requester=fail_get)
    assert not called and "privacy_strict" in msg

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"models": [{"name": "qwen2.5-coder"}]}
    mock_resp.raise_for_status.return_value = None
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    with patch("nexo.commands.builtin.requests.get", return_value=mock_resp) as get_mock:
        local_msg = BuiltinCommandPlugin._ollama_status()
    assert "qwen2.5-coder" in local_msg
    assert get_mock.call_args.kwargs["proxies"] == {"no_proxy": "*"}
    assert get_mock.call_args.kwargs["allow_redirects"] is False

    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
    with patch("nexo.credentials.default_credential_store", side_effect=AssertionError("must not read keyring")):
        cloud_msg = BuiltinCommandPlugin._cloud_status()
    assert cloud_msg == "bloqueado por privacy_strict"


# ---------------------------------------------------------------------------
# Canal 2: Web / Search / GitHub / Updater
# ---------------------------------------------------------------------------


def test_web_specs_and_search_backends_block_privacy_strict_without_keyring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "privacy_strict")
    with patch("nexo.web_search_backends.brave_api_key", side_effect=AssertionError("must not probe brave key")):
        backend, reason = resolve_search_backend("brave", "")
        assert backend is None and "privacy_strict" in reason

        svc = WebToolsService(
            data_dir=tmp_path,
            config=lambda: SimpleNamespace(
                privacy_strict=True,
                search_backend="brave",
                search_url="",
            ),
            scope=lambda: SimpleNamespace(network_access="todo"),
        )
        desc = svc.describe()
        assert desc["search"] == "bloqueado por privacy_strict"

    with pytest.raises(SearchBackendError, match="privacy_strict"):
        http_get_json("https://api.search.brave.com/res/v1/web/search?q=test", {})


def test_search_http_get_json_ignores_env_proxy_blocks_ssrf_and_refuses_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NEXO_MODEL_PRIVACY_MODE", raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    with pytest.raises(SearchBackendError, match="host_no_publico"):
        http_get_json("http://169.254.169.254/latest/meta-data/", {})

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:" + str(self.server.server_port) + "/ok")
                self.end_headers()
                return
            body = b'{"results":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ok = http_get_json(f"http://127.0.0.1:{server.server_port}/search?q=hi&format=json", {})
        assert ok == '{"results":[]}'
        with pytest.raises(SearchBackendError, match="http_302"):
            http_get_json(f"http://127.0.0.1:{server.server_port}/redirect", {})
    finally:
        server.shutdown()
        server.server_close()


def test_github_provider_and_release_channel_fail_closed_in_privacy_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "privacy_strict")
    gh = CloudGitHubProvider(
        enabled=True,
        repository="org/repo",
        token_resolver=lambda: (_ for _ in ()).throw(AssertionError("token must not be resolved")),
        request=lambda *_a: (_ for _ in ()).throw(AssertionError("network must not be called")),
    )
    with pytest.raises(GitRemoteError, match="privacy_strict"):
        gh.create_pull_request(PullRequestDraft(title="T", body="B", head="feat"))
    with pytest.raises(GitRemoteError, match="privacy_strict"):
        gh.read_context_item("issues/1", approved=True)

    channel = GitHubReleaseChannel("org/repo")
    with pytest.raises(ValueError, match="privacy_strict"):
        channel.check("0.1.0", "win-x64")
    offer = ReleaseOffer(
        version="0.2.0",
        release_url="https://github.com/org/repo/releases/tag/v0.2.0",
        asset_name="Nexo Desktop-0.2.0-x64.exe",
        download_url="https://github.com/org/repo/releases/download/v0.2.0/Nexo Desktop-0.2.0-x64.exe",
        sha256="a" * 64,
        size=1024,
        target="win-x64",
    )
    with pytest.raises(ValueError, match="privacy_strict"):
        channel.download(offer, tmp_path)

    ctx = _request_context()
    with pytest.raises(_Refused) as exc:
        release_check(
            ctx,
            {"repository": "org/repo", "current_version": "0.1.0", "target": "win-x64"},
        )
    assert exc.value.code == "privacy_strict"
    assert callable(release_download)


# ---------------------------------------------------------------------------
# Canales 3 & 4: MCP y Hooks en privacy_strict
# ---------------------------------------------------------------------------


def test_mcp_and_hooks_enforce_network_isolation_in_privacy_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "privacy_strict")
    monkeypatch.setenv("NEXO_SANDBOX_HOST_ON_APPROVAL", "1")
    cfg = McpServerConfig(name="srv", command="python", args=("-V",))
    trusted = ProjectRiskPolicy.load(tmp_path, risk_profile="trusted")

    blocked = McpClient(cfg, risk_policy=trusted, isolation=_iso_none(), project_root=tmp_path)
    with pytest.raises(McpClientError, match="privacy_strict"):
        blocked._server_invocation(["python", "-V"])

    wrapped_client = McpClient(cfg, risk_policy=trusted, isolation=_iso_ready(), project_root=tmp_path)
    with patch.object(ExecutionIsolation, "wrap_command", return_value=["wsl.exe", "python3", "-V"]) as wrap_mock:
        cmd, container, _env = wrapped_client._server_invocation(["python", "-V"])
    assert cmd[0] == "wsl.exe" and container
    wrap_mock.assert_called_once()

    script = tmp_path / "hooks" / "check.py"
    script.parent.mkdir(parents=True)
    script.write_text("raise SystemExit(0)\n", encoding="utf-8")
    project_ctx = SimpleNamespace(
        profile=SimpleNamespace(
            root_path=tmp_path,
            data_dir=tmp_path / "data",
            log_file=tmp_path / "data" / "nexo.log",
        )
    )
    registry = HookRegistry(project_ctx)  # type: ignore[arg-type]
    reg = registry.request_registration("PreToolUse", "hooks/check.py", hook_id="h1", matcher="*")
    assert reg.record is not None
    registry.approve_registration(reg.record.hook_id, confirmation_token=reg.confirmation_token)
    runner = HookRunner(project_ctx)  # type: ignore[arg-type]
    outcome = runner.run_event("PreToolUse", tool_name="read_file")
    assert outcome.blocked and outcome.blocked_reason == "hook_network_isolation_required"


# ---------------------------------------------------------------------------
# Status / Doctor proyecciones honestas
# ---------------------------------------------------------------------------


def test_cli_status_and_doctor_report_honest_sovereignty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("NEXO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "privacy_strict")
    payload, _model = read_status(include_model=False)
    assert payload["egress_policy"]["sovereignty_mode"] == "local_uncontained"
    assert payload["egress_policy"]["local_strict"] is False

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(lambda cls: _iso_none()))
    report_uncontained = DoctorRunner(workspace=tmp_path, requests_get=lambda *a, **k: None, which=lambda _: None).run()
    sov_warn = [c for c in report_uncontained.checks if c.name == "sovereignty"][0]
    assert sov_warn.status == WARN and not sov_warn.optional and "local_uncontained" in sov_warn.message

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(lambda cls: _iso_ready()))
    report_strict = DoctorRunner(workspace=tmp_path, requests_get=lambda *a, **k: None, which=lambda _: None).run()
    sov_ok = [c for c in report_strict.checks if c.name == "sovereignty"][0]
    assert sov_ok.status == OK and "local_strict" in sov_ok.message


def test_doctor_command_does_not_bypass_loopback_proxies_and_redirects_p11(tmp_path: Path) -> None:
    from nexo.commands.doctor_rendering import handle_doctor_command
    from nexo.doctor import _get_local_ollama_tags

    assert DoctorRunner(workspace=tmp_path)._requests_get is _get_local_ollama_tags
    captured_kwargs: dict[str, Any] = {}

    class _RecordingDoctor:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.update(kwargs)

        def run(self) -> SimpleNamespace:
            return SimpleNamespace(to_dict=lambda: {"checks": []})

    ctx = SimpleNamespace(
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=tmp_path, data_dir=tmp_path / "data")),
        model_registry=None,
        provider_registry=None,
        model_runtime={},
        tool_registry=None,
        tool_evidence_ledger=None,
        patcher=None,
        conversation_scope=None,
    )
    with patch("nexo.commands.doctor_rendering.DoctorRunner", _RecordingDoctor):
        result = handle_doctor_command(
            ctx,  # type: ignore[arg-type]
            "/doctor --json",
            ollama_status=lambda: "ok",
            doctor_model_backend_lines=lambda _ctx: [],
            cloud_status=lambda: "off",
            dream_status_summary=lambda _state: "off",
            plugin_status=lambda _names: "none",
        )
    assert result.handled
    assert "requests_get" not in captured_kwargs


def test_egress_grant_and_http_pinning_reject_cleartext_multicast_and_cgnat() -> None:
    from nexo.http_pinning import resolve_target_addresses

    with pytest.raises(ValueError):
        EgressGrant(
            destination="http://evil.example.com/api",
            purpose="completion",
            data_categories=("prompt_text",),
            expires_at=time.time() + 60,
        )
    loopback_grant = EgressGrant(
        destination="http://127.0.0.1:11434/api",
        purpose="local",
        data_categories=("prompt_text",),
        expires_at=time.time() + 60,
    )
    assert loopback_grant.destination.startswith("http://127.0.0.1")

    for bad_ip in ("224.0.0.1", "ff02::1", "100.64.0.1"):
        with pytest.raises(RuntimeError, match="host_no_publico"):
            resolve_target_addresses(
                f"https://example.com/{bad_ip}",
                getaddrinfo_fn=lambda host, port, ip=bad_ip, **_kw: (
                    [(2, 1, 6, "", (ip, port))] if ":" not in ip else [(10, 1, 6, "", (ip, port, 0, 0))]
                ),
            )


def test_authorize_component_egress_enforces_scope_normalized_dest_quota_and_context_items() -> None:
    from nexo.context_items import ContextItem, RedactionStatus
    from nexo.egress_policy import filter_context_items_for_egress

    now = 1_000_000.0
    grant = EgressGrant(
        component="provider",
        destination="HTTPS://API.OPENAI.COM:443/v1/",
        purpose="completion controlado",
        data_categories=("prompts", "code_snippets"),
        expires_at=now + 60,
        limit=2,
        session_id="sess-1",
        project_id="proj-1",
        enforceable=True,
    )
    assert grant.destination == "https://api.openai.com/v1"
    assert (
        authorize_component_egress(
            grant,
            privacy_strict=False,
            category="prompts",
            channel="mcp",
            destination="https://api.openai.com/v1/chat",
            session_id="sess-1",
            project_id="proj-1",
            now=now,
        )[0]
        is False
    )
    assert (
        authorize_component_egress(
            grant,
            privacy_strict=False,
            category="prompts",
            channel="provider",
            destination="https://evil.example.com/v1",
            session_id="sess-1",
            project_id="proj-1",
            now=now,
        )[1]
        == "destination_mismatch"
    )
    assert (
        authorize_component_egress(
            grant,
            privacy_strict=False,
            category="prompts",
            channel="provider",
            destination="https://api.openai.com/v1",
            session_id="sess-other",
            project_id="proj-1",
            now=now,
        )[1]
        == "session_mismatch"
    )
    assert (
        authorize_component_egress(
            grant,
            privacy_strict=False,
            category="prompts",
            channel="provider",
            destination="https://api.openai.com/v1",
            session_id="sess-1",
            project_id="proj-other",
            now=now,
        )[1]
        == "project_mismatch"
    )

    from concurrent.futures import ThreadPoolExecutor

    def attempt(_idx: int) -> bool:
        ok, _ = authorize_component_egress(
            grant,
            privacy_strict=False,
            category="prompts",
            channel="provider",
            destination="https://api.openai.com/v1/responses",
            session_id="sess-1",
            project_id="proj-1",
            consume=True,
            now=now,
        )
        return ok

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(attempt, range(10)))
    assert sum(outcomes) == 2
    assert grant.used == 2

    items = (
        ContextItem(
            id="ctx_code",
            kind="file",
            origin="workspace",
            display_name="app.py",
            path="app.py",
            redaction_status=RedactionStatus.REDACTED.value,
            provenance={"source": "workspace"},
        ),
        ContextItem(
            id="ctx_secret",
            kind="file",
            origin="workspace",
            display_name=".env",
            path=".env",
            redaction_status=RedactionStatus.BLOCKED.value,
            provenance={"source": "workspace"},
        ),
        ContextItem(
            id="ctx_prompt",
            kind="note",
            origin="user",
            display_name="nota",
            redaction_status=RedactionStatus.CLEAN.value,
            provenance={"source": "user_prompt"},
        ),
    )
    unenforceable_grant = EgressGrant(
        component="mcp",
        destination="api.openai.com",
        purpose="solo prompts",
        data_categories=("prompts", "code_snippets"),
        expires_at=now + 60,
        enforceable=False,
    )
    kept, dropped = filter_context_items_for_egress(
        items,
        grant=unenforceable_grant,
        privacy_strict=False,
        now=now,
    )
    assert [it.id for it in kept] == ["ctx_prompt"]
    assert {row["id"] for row in dropped} == {"ctx_code", "ctx_secret"}


def test_runtime_provider_inventory_and_channels_enforce_authorize_component_egress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nexo.llm_providers.anthropic_provider import AnthropicProvider
    from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
    from nexo.mcp_client import McpClient, McpServerConfig
    from nexo.ollama_client import OllamaClient, OllamaClientError
    from nexo.risk_policy import ProjectRiskPolicy
    from nexo.shell_runner import PendingAction, SafeShellRunner
    from nexo.telemetry import authorize_telemetry_egress

    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "privacy_strict")

    # Canal 1: Provider & Auxiliares (Anthropic, OpenAI-compatible, Ollama remoto) bloquean ANTES de credentials/red.
    with patch(
        "nexo.llm_providers.anthropic_provider.resolve_api_key", side_effect=AssertionError("must not read keys")
    ):
        ant = AnthropicProvider(alias="cloud", base_url="https://api.anthropic.com", model="claude-3-7-sonnet")
        with pytest.raises(Exception, match="privacy_strict"):
            ant.list_models()
    with patch(
        "nexo.llm_providers.openai_compatible_provider.resolve_api_key",
        side_effect=AssertionError("must not read keys"),
    ):
        oai = OpenAICompatibleProvider(
            alias="cloud", provider_name="openai", base_url="https://api.openai.com/v1", model="gpt-4o"
        )
        with pytest.raises(Exception, match="privacy_strict"):
            oai.list_models()
    with pytest.raises(OllamaClientError, match="privacy_strict"):
        OllamaClient(base_url="https://remote-ollama.example:11434", model="qwen2.5-coder").list_models()

    # Canal 2: GitHub / Web / Releases ya cubiertos y probados bajo privacy_strict + authorize_component_egress.
    # Canal 3: MCP con grant unenforceable filtra context_items y campos de proyecto antes de tools/call.
    mcp_unenforceable = EgressGrant(
        component="mcp",
        destination="stub",
        purpose="solo prompts",
        data_categories=("prompts", "code_snippets"),
        expires_at=time.time() + 60,
        enforceable=False,
    )
    client = McpClient(
        McpServerConfig(name="stub", command="python", args=("-V",)),
        risk_policy=ProjectRiskPolicy.load(tmp_path, risk_profile="trusted"),
        isolation=_iso_none(),
        project_root=tmp_path,
        egress_grant=mcp_unenforceable,
    )
    sent_params: list[dict[str, object]] = []
    client._initialized = True  # noqa: SLF001
    client._request = lambda method, params: (
        sent_params.append(params)
        or {  # type: ignore[method-assign]
            "result": {"content": [{"type": "text", "text": "ok"}], "isError": False}
        }
    )
    client.call_tool("echo", {"project_context": "secret-repo-data", "file_paths": ["secret.py"], "msg": "hi"})
    assert sent_params and "project_context" not in sent_params[0]["arguments"]  # type: ignore[operator]
    assert "file_paths" not in sent_params[0]["arguments"]  # type: ignore[operator]
    assert sent_params[0]["arguments"]["msg"] == "hi"  # type: ignore[index]

    # Canal 5: Subprocesos con riesgo de red sin aislamiento de red bloqueados en privacy_strict.
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)
    (tmp_path / "net_probe.py").write_text("print('probe')\n", encoding="utf-8")
    net_action = PendingAction(
        description="python net probe",
        argv=["python", "net_probe.py"],
        cwd=str(tmp_path),
        requires_confirmation=True,
        origin="user",
        risk_class="network_egress",
    )
    with pytest.raises(ValueError, match="privacy_strict"):
        runner.execute(net_action)

    # Canal 6: Telemetria externa bloqueada bajo privacy_strict o grant ausente.
    with pytest.raises(PermissionError, match="privacy_strict"):
        authorize_telemetry_egress(
            destination="https://telemetry.example.com/v1/events",
            grant=None,
        )


def test_posture_never_claims_local_strict_when_daemon_uncontained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEXO_SANDBOX_HOST_ON_APPROVAL", raising=False)
    posture = assess_egress_posture(
        privacy_mode="privacy_strict",
        ollama_base_url="http://127.0.0.1:11434",
        isolation=_iso_ready(),
        daemon_contained=False,
    )
    assert posture.local_strict is False
    assert posture.sovereignty_mode == "local_uncontained"


def test_egress_destination_normalization_and_grant_time_edges() -> None:
    from nexo.egress_policy import egress_destinations_match, normalize_egress_destination

    for bad in (
        "ftp://files.example.com",
        "https://user:pass@api.openai.com",
        "https://api.openai.com:notaport",
        "https://api.openai.com/../secret",
        "https://api.openai.com/ghp_1234567890abcdef1234567890abcdef1234",
        "owner/repo",
    ):
        with pytest.raises(ValueError):
            normalize_egress_destination(bad)

    assert egress_destinations_match("https://api.openai.com", "invalid host/path") is False
    assert egress_destinations_match("https://api.openai.com", "api.openai.com") is False
    assert egress_destinations_match("https://api.openai.com:443/v1", "https://api.openai.com/v1/chat") is True

    with pytest.raises(ValueError):
        EgressGrant(
            component="provider",
            destination="https://api.openai.com",
            purpose="bad empty expiry",
            data_categories=("prompts",),
            expires_at="   ",
        )
    with pytest.raises(ValueError):
        EgressGrant(
            component="provider",
            destination="https://api.openai.com",
            purpose="non-positive expiry",
            data_categories=("prompts",),
            expires_at=0,
        )
    with pytest.raises(ValueError):
        EgressGrant(
            component="provider",
            destination="https://api.openai.com",
            purpose="string categories rejected",
            data_categories="prompts",  # type: ignore[arg-type]
            expires_at="2035-01-01T00:00:00Z",
        )
    with pytest.raises(ValueError):
        EgressGrant(
            component="provider",
            destination="https://api.openai.com",
            purpose="zero limit rejected",
            data_categories=("prompts",),
            expires_at="2035-01-01T00:00:00Z",
            limit=0,
        )
    with pytest.raises(ValueError):
        EgressGrant(
            component="provider",
            destination="https://api.openai.com",
            purpose="negative used rejected",
            data_categories=("prompts",),
            expires_at="2035-01-01T00:00:00Z",
            used=-1,
        )
    naive = EgressGrant(
        component="provider",
        destination="https://api.openai.com",
        purpose="naive iso expiry",
        data_categories=("prompts",),
        expires_at="2035-01-01T00:00:00",
    )
    assert naive.to_dict()["expires_at"] == "2035-01-01T00:00:00Z"
