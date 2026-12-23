"""Opaque-box E2E harness helpers: CLI runner, loopback Ollama/HTTP, MCP stdio, Pilot, and traffic observer."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from tests.textual_pilot_utils import PilotTestCase, asyncio_debug_requested

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_MODULE = "nexo.cli"

if not (REPO_ROOT / "nexo" / "cli.py").is_file():  # pragma: no cover - defensive invariant
    raise RuntimeError(f"Expected active Nexo package under {REPO_ROOT / 'nexo'}")

_STRIPPED_ENV_KEYS = frozenset(
    {
        "NEXO_DATA_DIR",
        "NEXO_MODELS_FILE",
        "NEXO_HTTP_TOKEN",
        "NEXO_SANDBOX_PROVIDER",
        "NEXO_SANDBOX_MODE",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "DEEPSEEK_API_KEY",
        "GEMINI_API_KEY",
        "OPENROUTER_API_KEY",
        "XAI_API_KEY",
    }
)


@dataclass(frozen=True)
class CliResult:
    """Captured result from an opaque-box ``python -m nexo.cli`` invocation."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration_ms: int

    def json_stdout(self) -> dict[str, Any]:
        return parse_cli_json(self.stdout)

    def json_stderr(self) -> dict[str, Any]:
        return parse_cli_json(self.stderr)

    def json_payload(self) -> dict[str, Any]:
        text = self.stdout if self.stdout.strip() else self.stderr
        return parse_cli_json(text)


def parse_cli_json(text: str) -> dict[str, Any]:
    """Parse a single clean JSON object from CLI stdout/stderr."""
    raw = text.strip()
    if not raw:
        raise AssertionError("Expected JSON CLI output, got empty text")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AssertionError(f"Expected clean JSON CLI output, got {exc}: {raw[:400]!r}") from exc
    if not isinstance(parsed, dict):
        raise AssertionError(f"Expected JSON object payload, got {type(parsed).__name__}: {parsed!r}")
    return parsed


def assert_cli_envelope(
    payload: Mapping[str, Any],
    *,
    schema: str,
    command: str | None = None,
    ok: bool,
    exit_code: int,
    reason: str | None = None,
) -> Mapping[str, Any]:
    """Verify the standard ``nexo.<resource>/1`` JSON envelope contract."""
    assert payload.get("schema") == schema, f"Unexpected schema: {payload!r}"
    if command is not None:
        assert payload.get("command") == command, f"Unexpected command: {payload!r}"
    assert payload.get("ok") is ok, f"Unexpected ok={payload.get('ok')!r}: {payload!r}"
    expected_status = "ok" if ok else "error"
    assert payload.get("status") == expected_status, f"Unexpected status: {payload!r}"
    assert payload.get("exit_code") == exit_code, f"Unexpected exit_code: {payload!r}"
    assert "reason" in payload and "error" in payload, f"Missing reason/error keys: {payload!r}"
    if reason is not None:
        assert payload.get("reason") == reason, f"Unexpected reason: {payload!r}"
    return payload


def assert_exec_payload(
    payload: Mapping[str, Any],
    *,
    status: str,
    exit_code: int,
    reason: str | None = None,
) -> Mapping[str, Any]:
    """Verify the ``nexo.exec/1`` JSON payload contract."""
    assert payload.get("schema") == "nexo.exec/1", f"Unexpected exec schema: {payload!r}"
    assert payload.get("status") == status, f"Unexpected exec status: {payload!r}"
    assert payload.get("exit_code") == exit_code, f"Unexpected exec exit_code: {payload!r}"
    assert "reason" in payload and "error" in payload, f"Missing reason/error keys: {payload!r}"
    if reason is not None:
        assert payload.get("reason") == reason, f"Unexpected exec reason: {payload!r}"
    return payload


def build_isolated_env(
    *,
    cwd: Path,
    data_root: Path | None = None,
    home_dir: Path | None = None,
    appdata_dir: Path | None = None,
    localappdata_dir: Path | None = None,
    xdg_data_dir: Path | None = None,
    xdg_config_dir: Path | None = None,
    overrides: Mapping[str, str | None] | None = None,
) -> dict[str, str]:
    """Build an isolated subprocess environment pinned to the active worktree."""
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key.startswith("CHATBOT_") or key in _STRIPPED_ENV_KEYS:
            continue
        env[key] = value

    existing_pythonpath = env.get("PYTHONPATH", "").strip()
    env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else str(REPO_ROOT)

    resolved_home = (home_dir or (cwd.parent / "h")).resolve()
    resolved_data = (data_root or (cwd.parent / "d")).resolve()
    resolved_app = (appdata_dir or (resolved_home / "a")).resolve()
    resolved_local = (localappdata_dir or (resolved_home / "l")).resolve()
    resolved_xdg_data = (xdg_data_dir or (resolved_home / "s")).resolve()
    resolved_xdg_conf = (xdg_config_dir or (resolved_home / "c")).resolve()
    for directory in (resolved_home, resolved_data, resolved_app, resolved_local, resolved_xdg_data, resolved_xdg_conf):
        directory.mkdir(parents=True, exist_ok=True)

    env.update(
        {
            "NEXO_WORKSPACE": str(cwd.resolve()),
            "NEXO_DATA_HOME": str(resolved_data),
            "HOME": str(resolved_home),
            "USERPROFILE": str(resolved_home),
            "APPDATA": str(resolved_app),
            "LOCALAPPDATA": str(resolved_local),
            "XDG_DATA_HOME": str(resolved_xdg_data),
            "XDG_CONFIG_HOME": str(resolved_xdg_conf),
            "NEXO_LICENSE_FILE": str(resolved_local / "lic.json"),
            "NEXO_LICENSE_ENFORCEMENT": "0",
            "NEXO_CREDENTIALS_FILE": str(resolved_app / "cred.json"),
            "NEXO_USER_CONFIG": str(resolved_app / "uconf.json"),
            "NEXO_ALLOW_FILE_CREDENTIALS": "1",
            "NEXO_BRIDGE_WARM_ISOLATION": "0",
            "OLLAMA_BASE_URL": "http://127.0.0.1:9",
            "EMBEDDING_ALLOW_DOWNLOAD": "0",
            "NEXO_NO_ANSI": "1",
            "NO_COLOR": "1",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )

    if overrides:
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
    return env


def run_nexo_cli(
    args: Sequence[str],
    *,
    cwd: Path,
    data_root: Path | None = None,
    home_dir: Path | None = None,
    stdin_text: str | None = None,
    env: Mapping[str, str | None] | None = None,
    timeout: float = 90.0,
    inject_data_root_flag: bool = False,
) -> CliResult:
    """Invoke ``python -m nexo.cli`` in a clean subprocess anchored to ``REPO_ROOT``."""
    cmd_args = list(args)
    if inject_data_root_flag and data_root is not None and "--data-root" not in cmd_args:
        cmd_args.extend(["--data-root", str(data_root)])
    argv = (sys.executable, "-m", CLI_MODULE, *cmd_args)
    proc_env = build_isolated_env(cwd=cwd, data_root=data_root, home_dir=home_dir, overrides=env)
    started = time.perf_counter()
    if stdin_text is None:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=proc_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    else:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=proc_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    try:
        stdout, stderr = proc.communicate(input=stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        raise
    duration_ms = int((time.perf_counter() - started) * 1000)
    return CliResult(
        argv=argv,
        returncode=int(proc.returncode),
        stdout=stdout or "",
        stderr=stderr or "",
        duration_ms=duration_ms,
    )


def init_git_repo(workspace: Path, files: Mapping[str, str] | None = None) -> Path:
    """Initialize a deterministic local git repository inside ``workspace``."""
    workspace.mkdir(parents=True, exist_ok=True)
    for rel, content in (files or {"app.py": "def hello() -> str:\n    return 'hola'\n"}).items():
        target = workspace / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git_env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_NAME": "Nexo E2E",
        "GIT_AUTHOR_EMAIL": "e2e@example.local",
        "GIT_COMMITTER_NAME": "Nexo E2E",
        "GIT_COMMITTER_EMAIL": "e2e@example.local",
    }
    for cmd in (
        ("git", "init"),
        ("git", "config", "user.name", "Nexo E2E"),
        ("git", "config", "user.email", "e2e@example.local"),
        ("git", "add", "."),
        ("git", "commit", "-m", "initial"),
    ):
        completed = subprocess.run(
            cmd,
            cwd=str(workspace),
            env=git_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"git command {cmd} failed: {completed.stdout}\n{completed.stderr}")
    return workspace


class LoopbackOllamaServer:
    """Loopback HTTP fake Ollama/OpenAI-compatible server for opaque-box E2E turns."""

    def __init__(self, models: Sequence[str] = ("deepseek-coder-v2:16b", "llama3:latest")) -> None:
        self.models = tuple(models)
        self._lock = threading.RLock()
        self._replies: deque_list = []
        self._responder: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def enqueue_reply(
        self,
        *,
        content: str = "ok",
        tool_calls: Sequence[dict[str, Any]] = (),
        status: int = 200,
        error: str = "",
        prompt_eval_count: int = 25,
        eval_count: int = 12,
    ) -> None:
        with self._lock:
            self._replies.append(
                {
                    "content": content,
                    "tool_calls": list(tool_calls),
                    "status": status,
                    "error": error,
                    "prompt_eval_count": prompt_eval_count,
                    "eval_count": eval_count,
                }
            )

    def set_responder(self, responder: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        with self._lock:
            self._responder = responder

    def _next_chat_reply(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._responder is not None:
                return self._responder(body)
            if self._replies:
                return self._replies.pop(0)
            return {
                "content": "Respuesta loopback por defecto.",
                "tool_calls": [],
                "status": 200,
                "error": "",
                "prompt_eval_count": 10,
                "eval_count": 5,
            }

    def __enter__(self) -> LoopbackOllamaServer:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: object) -> None:
                return None

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8", errors="replace"))
                    return data if isinstance(data, dict) else {}
                except ValueError:
                    return {}

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                with parent._lock:
                    parent.requests.append({"method": "GET", "path": path, "headers": dict(self.headers), "body": None})
                if path == "/api/tags":
                    self._send_json(200, {"models": [{"name": name} for name in parent.models]})
                    return
                if path == "/v1/models":
                    self._send_json(200, {"data": [{"id": name, "object": "model"} for name in parent.models]})
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                body = self._read_json()
                with parent._lock:
                    parent.requests.append(
                        {"method": "POST", "path": path, "headers": dict(self.headers), "body": body}
                    )
                if path == "/api/show":
                    self._send_json(
                        200,
                        {
                            "capabilities": ["completion", "tools"],
                            "details": {"family": "nexo-test", "parameter_size": "7B", "quantization_level": "Q4_0"},
                        },
                    )
                    return
                if path == "/api/chat":
                    reply = parent._next_chat_reply(body)
                    status = int(reply.get("status", 200))
                    if status >= 400:
                        self._send_json(status, {"error": str(reply.get("error", "error"))})
                        return
                    message: dict[str, Any] = {"role": "assistant", "content": str(reply.get("content", ""))}
                    if reply.get("tool_calls"):
                        message["tool_calls"] = list(reply["tool_calls"])
                    payload = {
                        "model": body.get("model", parent.models[0]),
                        "message": message,
                        "done": True,
                        "done_reason": "stop",
                        "prompt_eval_count": int(reply.get("prompt_eval_count", 16)),
                        "eval_count": int(reply.get("eval_count", 8)),
                    }
                    if body.get("stream"):
                        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/x-ndjson")
                        self.send_header("Content-Length", str(len(line)))
                        self.end_headers()
                        self.wfile.write(line)
                    else:
                        self._send_json(200, payload)
                    return
                if path == "/v1/chat/completions":
                    reply = parent._next_chat_reply(body)
                    self._send_json(
                        int(reply.get("status", 200)),
                        {
                            "id": "chatcmpl-e2e",
                            "object": "chat.completion",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": str(reply.get("content", ""))},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {"prompt_tokens": 16, "completion_tokens": 8},
                        },
                    )
                    return
                self._send_json(404, {"error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, name="e2e-loopback-ollama", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


deque_list = list[dict[str, Any]]


@contextmanager
def start_nexo_http_api(
    workspace: Path,
    data_root: Path,
    *,
    auth_token: str = "e2e-http-token-12345",
    with_engine: bool = False,
) -> Iterator[tuple[HTTPServer, str, str]]:
    """Start the real ``nexo.http_server`` on loopback port 0 and close cleanly."""
    from nexo.agent_runtime import AgentRuntime
    from nexo.config import Settings
    from nexo.core import ChatbotEngine
    from nexo.http_server import start_server

    engine = None
    runtime: AgentRuntime
    if with_engine:
        engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-e2e",
            data_root=data_root,
            primary_working_directory=workspace,
            open_as_project=True,
        )
        runtime = engine.agent_runtime
    else:
        from nexo.event_bus import EventBus
        from nexo.operational_memory import OperationalMemory

        settings = Settings(workspace_path=workspace)
        event_bus = EventBus.for_data_dir(data_root)
        operational_memory = OperationalMemory.for_data_dir(data_root)
        runtime = AgentRuntime.for_project(
            project_root=workspace,
            data_dir=data_root,
            event_bus=event_bus,
            operational_memory=operational_memory,
        )
        del settings

    server = start_server(runtime, host="127.0.0.1", port=0, engine=engine, auth_token=auth_token)
    try:
        host, port = server.server_address[:2]
        yield server, f"http://{host}:{port}", auth_token
    finally:
        server.shutdown()
        server.server_close()
        if engine is not None:
            engine.close()


class LoopbackHttpHarness:
    """Custom loopback HTTP server for redirect/SSRF/web-fetch tests."""

    def __init__(self, handler_fn: Callable[[BaseHTTPRequestHandler, str, dict[str, str]], None]) -> None:
        self._handler_fn = handler_fn
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self._lock = threading.RLock()

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> LoopbackHttpHarness:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return None

            def do_GET(self) -> None:
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                with parent._lock:
                    parent.requests.append(("GET", self.path, hdrs))
                parent._handler_fn(self, self.path, hdrs)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, name="e2e-loopback-http", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


class McpStdioClient:
    """Subprocess stdio JSON-RPC client for ``python -m nexo.mcp_server``."""

    def __init__(
        self,
        *,
        workspace: Path,
        data_root: Path,
        home_dir: Path | None = None,
        conversation_id: str = "mcp-default",
        enable: bool = True,
        open_as_project: bool = True,
        env_overrides: Mapping[str, str | None] | None = None,
    ) -> None:
        self.workspace = workspace
        self.data_root = data_root
        self.home_dir = home_dir
        self.conversation_id = conversation_id
        self.enable = enable
        self.open_as_project = open_as_project
        self.env_overrides = env_overrides
        self._proc: subprocess.Popen[str] | None = None
        self._responses: queue.Queue[dict[str, Any] | BaseException] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._stderr_lines: list[str] = []
        self._stderr_thread: threading.Thread | None = None
        self._next_id = 0

    def __enter__(self) -> McpStdioClient:
        args = [sys.executable, "-m", "nexo.mcp_server", "--data-root", str(self.data_root)]
        if self.open_as_project:
            args.extend(["--workspace", str(self.workspace)])
        else:
            args.extend(["--working-directory", str(self.workspace)])
        args.extend(["--conversation-id", self.conversation_id])
        if self.enable:
            args.append("--enable")
        env = build_isolated_env(
            cwd=self.workspace,
            data_root=self.data_root,
            home_dir=self.home_dir,
            overrides=self.env_overrides,
        )
        self._proc = subprocess.Popen(
            args,
            cwd=str(self.workspace),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

        def read_stdout() -> None:
            assert self._proc is not None and self._proc.stdout is not None
            try:
                for line in self._proc.stdout:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    self._responses.put(json.loads(stripped))
            except BaseException as exc:  # pragma: no cover - defensive reader bridge
                self._responses.put(exc)

        def read_stderr() -> None:
            assert self._proc is not None and self._proc.stderr is not None
            for line in self._proc.stderr:
                self._stderr_lines.append(line.rstrip("\r\n"))

        self._reader = threading.Thread(target=read_stdout, name="e2e-mcp-stdout", daemon=True)
        self._stderr_thread = threading.Thread(target=read_stderr, name="e2e-mcp-stderr", daemon=True)
        self._reader.start()
        self._stderr_thread.start()
        return self

    def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 20.0) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdin is not None
        self._next_id += 1
        req_id = self._next_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            remaining = max(0.05, deadline - time.monotonic())
            try:
                item = self._responses.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(f"MCP server timed out on {method}; stderr={self._stderr_lines[-5:]}") from exc
            if isinstance(item, BaseException):
                raise RuntimeError(f"MCP stdout reader failed: {item}") from item
            if item.get("id") == req_id:
                return item

    def __exit__(self, *_exc: object) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin and not self._proc.stdin.closed:
                    self._proc.stdin.close()
            except OSError:
                pass
            try:
                self._proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5.0)
            for stream in (self._proc.stdout, self._proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
        if self._reader is not None:
            self._reader.join(timeout=2.0)
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2.0)


class GatewayPilotTestCase(PilotTestCase):
    """Base TestCase for Textual Pilot suites without ``pytest-asyncio``."""


def run_tui_pilot(coro_factory: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
    """Run an async Textual Pilot coroutine via ``asyncio.run`` with repo debug policy."""

    async def _runner() -> Any:
        asyncio.get_running_loop().set_debug(asyncio_debug_requested())
        return await coro_factory()

    return asyncio.run(_runner())


async def wait_until(pilot: Any, predicate: Callable[[], bool], *, timeout: float = 10.0) -> None:
    """Poll ``predicate()`` cleanly inside a Textual Pilot run."""
    deadline = time.monotonic() + timeout
    await pilot.pause(0.02)
    while True:
        try:
            if predicate():
                return
        except Exception:  # noqa: BLE001 - widgets may still be mounting
            pass
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for observable TUI condition")
        await pilot.pause(0.02)


async def wait_for_screen(app: Any, pilot: Any, screen_type: type[Any], *, timeout: float = 10.0) -> None:
    """Wait until ``app.screen`` is an instance of ``screen_type``."""
    deadline = time.monotonic() + timeout
    while not isinstance(app.screen, screen_type) and time.monotonic() < deadline:
        await pilot.pause(0.02)
    if not isinstance(app.screen, screen_type):
        raise AssertionError(f"Expected screen {screen_type.__name__}, got {type(app.screen).__name__}")


@contextmanager
def build_tui_bridge_app(
    *,
    data_root: Path,
    conversation_id: str = "cli-default",
) -> Iterator[Any]:
    """Build a real ``TerminalFaceApp`` wired to ``production_multiplexer_factory``."""
    from nexo.terminal.app import TerminalFaceApp
    from nexo.terminal.bridge_client import TerminalBridgeClient, production_multiplexer_factory

    client = TerminalBridgeClient(production_multiplexer_factory(data_root=data_root, conversation_id=conversation_id))
    app = TerminalFaceApp(bridge=client)
    try:
        yield app
    finally:
        try:
            client.close(timeout=5.0)
        except Exception:
            pass


class ExternalTrafficMonitor:
    """Outside-process network canary + process-tree socket/DNS audit observer for DU-1 (F21).

    Starts real TCP and UDP loopback canary servers in the test harness process (simulating
    external endpoints/DNS) AND installs a temporary ``sitecustomize.py`` audit hook in an
    external directory prepended to PYTHONPATH for Python processes. It logs
    socket and resolver calls from processes that load the hook. The canaries
    observe delivered traffic addressed to them; coverage does not extend to
    native transports or processes that do not load the hook.
    """

    def __init__(self, scratch_dir: Path) -> None:
        self.scratch_dir = scratch_dir
        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.scratch_dir / "egress_events.jsonl"
        self.hook_dir = self.scratch_dir / "obs_hook"
        self.hook_dir.mkdir(parents=True, exist_ok=True)
        self._tcp_sock: socket.socket | None = None
        self._udp_sock: socket.socket | None = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.wire_hits: list[dict[str, Any]] = []
        self._lock = threading.RLock()

    @property
    def tcp_port(self) -> int:
        assert self._tcp_sock is not None
        return int(self._tcp_sock.getsockname()[1])

    @property
    def udp_port(self) -> int:
        assert self._udp_sock is not None
        return int(self._udp_sock.getsockname()[1])

    def _write_sitecustomize(self) -> None:
        code = (
            "import json, os, sys\n"
            f"_LOG_PATH = {str(self.events_path)!r}\n"
            "def _nexo_e2e_audit(event, args):\n"
            "    if event in ('socket.connect', 'socket.sendto', 'socket.getaddrinfo'):\n"
            "        try:\n"
            "            detail = repr(args[1] if len(args) > 1 else args)\n"
            "            if event == 'socket.getaddrinfo':\n"
            "                detail = repr((args[0], args[1]))\n"
            "            with open(_LOG_PATH, 'a', encoding='utf-8') as f:\n"
            "                f.write(json.dumps({'pid': os.getpid(), 'event': event, 'target': detail}) + '\\n')\n"
            "        except Exception:\n"
            "            pass\n"
            "sys.addaudithook(_nexo_e2e_audit)\n"
        )
        (self.hook_dir / "sitecustomize.py").write_text(code, encoding="utf-8")

    def env_overrides(self) -> dict[str, str]:
        return {"PYTHONPATH": f"{self.hook_dir}{os.pathsep}{REPO_ROOT}"}

    def read_audit_events(self) -> list[dict[str, Any]]:
        if not self.events_path.is_file():
            return []
        items: list[dict[str, Any]] = []
        for line in self.events_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                items.append(json.loads(line))
        return items

    def external_connections(self, *, allow_endpoints: set[tuple[str, int]] | None = None) -> list[dict[str, Any]]:
        """Return observed attempts outside the explicitly allowed loopback endpoints."""
        allowed = allow_endpoints or set()
        hits: list[dict[str, Any]] = []
        for entry in self.read_audit_events():
            event = entry.get("event")
            try:
                target = ast.literal_eval(str(entry.get("target", "")))
            except (ValueError, SyntaxError):
                hits.append(entry)
                continue
            if isinstance(target, tuple) and len(target) >= 2:
                host, port = target[:2]
                if event == "socket.getaddrinfo" and host is None:
                    continue
                if (
                    event in ("socket.connect", "socket.getaddrinfo")
                    and isinstance(host, str)
                    and type(port) is int
                    and (host, port) in allowed
                ):
                    continue
            hits.append(entry)
        return hits

    def __enter__(self) -> ExternalTrafficMonitor:
        self._write_sitecustomize()
        self._tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._tcp_sock.bind(("127.0.0.1", 0))
        self._tcp_sock.listen(8)
        self._tcp_sock.settimeout(0.2)

        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp_sock.bind(("127.0.0.1", 0))
        self._udp_sock.settimeout(0.2)

        def tcp_loop() -> None:
            assert self._tcp_sock is not None
            while not self._stop.is_set():
                try:
                    conn, addr = self._tcp_sock.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                with conn:
                    with self._lock:
                        self.wire_hits.append({"proto": "tcp", "peer": addr})

        def udp_loop() -> None:
            assert self._udp_sock is not None
            while not self._stop.is_set():
                try:
                    data, addr = self._udp_sock.recvfrom(4096)
                except TimeoutError:
                    continue
                except OSError:
                    break
                with self._lock:
                    self.wire_hits.append({"proto": "udp", "peer": addr, "size": len(data)})

        for target, name in ((tcp_loop, "e2e-canary-tcp"), (udp_loop, "e2e-canary-udp")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        for sock in (self._tcp_sock, self._udp_sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        for t in self._threads:
            t.join(timeout=2.0)


def create_zip_file(dest: Path, entries: Mapping[str, bytes | str]) -> Path:
    """Create a standard deflated ZIP archive with deterministic entries."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            raw = data.encode("utf-8") if isinstance(data, str) else data
            zf.writestr(name, raw)
    return dest


def create_zip_bomb(dest: Path, *, member: str = "payload.bin", uncompressed_bytes: int = 8 * 1024 * 1024) -> Path:
    """Create a high-compression-ratio (>100:1) ZIP payload for ZipGuard boundary tests."""
    return create_zip_file(dest, {member: b"\x00" * uncompressed_bytes})


def create_traversal_zip(dest: Path, *, malicious_name: str = "../escape.txt") -> Path:
    """Create a ZIP containing a path-traversal member."""
    return create_zip_file(dest, {malicious_name: b"pwned"})
