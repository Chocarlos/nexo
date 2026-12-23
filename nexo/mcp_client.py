"""Synchronous stdio client for explicitly configured MCP tool servers."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import queue
import re
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic

from nexo.egress_policy import (
    EgressGrant,
    authorize_component_egress,
    filter_context_items_for_egress,
    is_privacy_strict,
)
from nexo.execution_isolation import (
    DETECTION_LOCK,
    ExecutionIsolation,
    isolation_required,
    isolation_wanted,
    new_container_name,
    sandbox_host_on_approval,
)
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy

LOGGER = logging.getLogger(__name__)
MCP_PROTOCOL_VERSION = "2025-06-18"
MAX_CONFIG_BYTES = 256 * 1024
MAX_TOOL_COUNT = 512
MAX_LIST_PAGES = 8
_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_ENV_REFERENCE_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]{0,127})\}$")
_SAFE_INHERITED_ENV = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "LC_ALL")


class McpClientError(RuntimeError):
    """Raised for invalid MCP config, transport failures, or protocol errors."""


def _reject_json_constant(value: str) -> None:
    raise ValueError("constante no permitida en JSON MCP")


@dataclass(frozen=True)
class McpEnvironmentReference:
    source: str
    name: str


@dataclass(frozen=True)
class McpServerConfig:
    name: str
    command: str
    args: tuple[str, ...] = ()
    environment: Mapping[str, McpEnvironmentReference] = field(default_factory=dict)
    disabled: bool = True
    timeout_seconds: float = 10.0
    max_message_bytes: int = 1024 * 1024
    working_directory: Path | None = None

    @classmethod
    def from_mapping(cls, name: str, value: object) -> McpServerConfig:
        if not _SERVER_NAME_RE.fullmatch(name):
            raise McpClientError("nombre de servidor MCP invalido")
        if not isinstance(value, dict):
            raise McpClientError(f"configuracion MCP invalida para {name}")
        allowed = {"command", "args", "env", "disabled", "timeout_seconds", "max_message_bytes"}
        if set(value) - allowed:
            raise McpClientError(f"campos MCP no admitidos para {name}")

        command = value.get("command")
        if not isinstance(command, str) or not command.strip() or "\x00" in command:
            raise McpClientError(f"command requerido para el servidor MCP {name}")
        raw_args = value.get("args", [])
        if not isinstance(raw_args, list) or len(raw_args) > 128:
            raise McpClientError(f"args invalidos para el servidor MCP {name}")
        args: list[str] = []
        for item in raw_args:
            if not isinstance(item, str) or "\x00" in item or len(item) > 8192:
                raise McpClientError(f"args invalidos para el servidor MCP {name}")
            args.append(item)

        raw_environment = value.get("env", {})
        if not isinstance(raw_environment, dict) or len(raw_environment) > 64:
            raise McpClientError(f"env invalido para el servidor MCP {name}")
        environment: dict[str, McpEnvironmentReference] = {}
        for target_name, reference in raw_environment.items():
            if not isinstance(target_name, str) or not _ENV_NAME_RE.fullmatch(target_name):
                raise McpClientError(f"nombre de variable env invalido para {name}")
            if isinstance(reference, str):
                match = _ENV_REFERENCE_RE.fullmatch(reference)
                if match is None:
                    raise McpClientError(f"env de {name} solo admite referencias del tipo ${{VARIABLE}}")
                environment[target_name] = McpEnvironmentReference("environment", match.group(1))
            elif isinstance(reference, dict) and set(reference) == {"credentialRef"}:
                credential_name = reference.get("credentialRef")
                if not isinstance(credential_name, str) or not credential_name.strip() or "\x00" in credential_name:
                    raise McpClientError(f"credentialRef invalido para {name}")
                environment[target_name] = McpEnvironmentReference("credential", credential_name.strip())
            else:
                raise McpClientError(f"env de {name} debe referenciar una variable o credencial guardada")

        disabled = value.get("disabled", True)
        if not isinstance(disabled, bool):
            raise McpClientError(f"disabled debe ser booleano para {name}")
        timeout = value.get("timeout_seconds", 10.0)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise McpClientError(f"timeout invalido para {name}")
        timeout_seconds = float(timeout)
        if not math.isfinite(timeout_seconds) or not 0.1 <= timeout_seconds <= 300:
            raise McpClientError(f"timeout fuera de rango para {name}")
        max_message_bytes = value.get("max_message_bytes", 1024 * 1024)
        if (
            isinstance(max_message_bytes, bool)
            or not isinstance(max_message_bytes, int)
            or not 1024 <= max_message_bytes <= 4 * 1024 * 1024
        ):
            raise McpClientError(f"max_message_bytes fuera de rango para {name}")
        return cls(
            name=name,
            command=command.strip(),
            args=tuple(args),
            environment=environment,
            disabled=disabled,
            timeout_seconds=timeout_seconds,
            max_message_bytes=max_message_bytes,
        )

    def child_environment(
        self,
        *,
        credential_resolver: Callable[[str], str] | None = None,
    ) -> dict[str, str]:
        environment = {key: os.environ[key] for key in _SAFE_INHERITED_ENV if os.environ.get(key)}
        for target_name, reference in self.environment.items():
            if reference.source == "environment":
                resolved = os.environ.get(reference.name)
            elif credential_resolver is not None:
                resolved = credential_resolver(reference.name)
            else:
                from nexo.credentials import default_credential_store

                resolved = default_credential_store().get(reference.name)
            if not isinstance(resolved, str) or not resolved:
                raise McpClientError(f"no se pudo resolver env configurado para {self.name}")
            environment[target_name] = resolved
        return environment


@dataclass(frozen=True)
class McpToolDescriptor:
    name: str
    description: str
    input_schema: dict[str, object]
    fingerprint: str = ""
    raw_descriptor: dict[str, object] | None = None


def descriptor_set_digest(descriptors: tuple[McpToolDescriptor, ...]) -> str:
    by_name = {descriptor.name: descriptor.fingerprint for descriptor in descriptors}
    if len(by_name) != len(descriptors) or any(not digest for digest in by_name.values()):
        raise McpClientError("Descriptores MCP ambiguos o sin huella")
    payload = json.dumps(by_name, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class McpToolResponse:
    text: str
    structured_content: dict[str, object] | None = None
    is_error: bool = False


class McpClient:
    """One MCP server process. All transport I/O is newline-delimited JSON-RPC."""

    def __init__(
        self,
        config: McpServerConfig,
        *,
        credential_resolver: Callable[[str], str] | None = None,
        risk_policy: ProjectRiskPolicy | None = None,
        isolation: ExecutionIsolation | None = None,
        project_root: Path | None = None,
        egress_grant: EgressGrant | None = None,
    ) -> None:
        self.config = config
        self._credential_resolver = credential_resolver
        self._risk_policy = risk_policy
        self._isolation = isolation
        self._project_root = Path(project_root) if project_root is not None else config.working_directory
        self._egress_grant = egress_grant
        self._verify_descriptors: Callable[[str], bool] | None = None
        self._descriptor_drift = False
        self._approved_descriptor_digest = ""
        self._container_name = ""
        self._process: subprocess.Popen[bytes] | None = None
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._writer_thread: threading.Thread | None = None
        self._writes: queue.Queue[tuple[bytes, queue.Queue[object]]] = queue.Queue(maxsize=64)
        self._pending: dict[int, queue.Queue[object]] = {}
        self._pending_lock = threading.RLock()
        self._request_id = 0
        self._failure: str = ""
        self._initialized = False
        self._closed = False

    def _isolation_ready(self) -> ExecutionIsolation:
        # Cerrojo y primer-resultado-gana: el gate y el envoltorio de una operacion leen el mismo tier.
        found = self._isolation
        if found is None:
            with DETECTION_LOCK:
                found = self._isolation
                if found is None:
                    found = self._isolation = ExecutionIsolation.detect()
        return found

    def _risk_profile(self) -> str:
        return str(getattr(self._risk_policy, "risk_profile", "") or "")

    def _fail_closed_reason(self) -> str:
        """Fail-closed (Ola 6 + Q1-A): untrusted/strict/privacy_strict exige tier real.

        ``/mcp connect`` es una aprobacion humana explicita: con
        ``NEXO_SANDBOX_HOST_ON_APPROVAL`` el usuario eligio correr en su equipo
        lo que aprueba a mano y se permite el host salvo en ``privacy_strict``.
        """
        strict_privacy = is_privacy_strict()
        if not (isolation_required(self._risk_profile()) or strict_privacy):
            return ""
        if self._project_root is None:
            return f"servidor MCP {self.config.name}: falta workspace para aislar el arranque (fail-closed)"
        if self._isolation_ready().can_execute_untrusted:
            return ""
        if not strict_privacy and sandbox_host_on_approval():
            return ""
        if strict_privacy:
            return (
                f"servidor MCP {self.config.name}: privacy_strict exige aislamiento de red real "
                "y no hay tier disponible; inicio bloqueado (fail-closed)"
            )
        return (
            f"servidor MCP {self.config.name}: el perfil {self._risk_profile()} exige aislamiento real "
            "y no hay tier disponible; inicio bloqueado (fail-closed)"
        )

    def _server_invocation(self, argv: list[str]) -> tuple[list[str], str, dict[str, str]]:
        """argv de arranque y nombre de contenedor del servidor MCP (Ola 5F, aislamiento v2).

        Con repo untrusted (o modo auto/strict o privacy_strict) y tier real el servidor
        corre dentro del aislamiento con stdin abierto para el JSON-RPC; en cualquier
        otro caso, host como siempre. Solo se resuelven credenciales despues
        de validar el ambito. El tier aplica su propia allowlist de entorno.
        """
        reason = self._fail_closed_reason()
        if reason:
            raise McpClientError(reason)
        strict_privacy = is_privacy_strict()
        if self._egress_grant is not None or strict_privacy:
            contained = bool(
                (self._project_root is not None)
                and self._isolation_ready().can_execute_untrusted
                and self._isolation_ready().net_isolated
            )
            effective_grant = self._egress_grant or EgressGrant(
                component="mcp",
                destination=self.config.name,
                purpose=f"mcp_server:{self.config.name}",
                data_categories=("prompts", "code_snippets", "tool_outputs") if contained else ("prompts",),
                expires_at=4_102_444_800.0,
                enforceable=contained,
            )
            if not contained:
                allowed, deny_reason = authorize_component_egress(
                    effective_grant,
                    privacy_strict=strict_privacy,
                    category="prompts",
                    channel="mcp",
                    destination=self.config.name,
                )
                if not allowed:
                    raise McpClientError(f"servidor MCP {self.config.name}: {deny_reason}")
        child_env = self.config.child_environment(credential_resolver=self._credential_resolver)
        if not (isolation_wanted(self._risk_profile()) or is_privacy_strict()):
            return argv, "", child_env
        isolation = self._isolation_ready()
        if not isolation.can_execute_untrusted or self._project_root is None:
            return argv, "", child_env
        container_name = new_container_name()
        try:
            wrapped = isolation.wrap_command(
                argv,
                cwd=self.config.working_directory or self._project_root,
                project_root=self._project_root,
                extra_env=child_env,
                name=container_name,
                interactive=True,
            )
        except (OSError, ValueError) as exc:
            raise McpClientError(f"servidor MCP {self.config.name}: no se puede aislar el arranque ({exc})") from exc
        return wrapped, container_name, child_env

    def _release_isolation(self) -> None:
        """docker run --rm limpia solo si el proceso termina; tras kill va explicito."""
        name = self._container_name
        if not name:
            return
        self._container_name = ""
        try:
            self._isolation_ready().force_remove(name)
        except OSError:
            LOGGER.debug("contenedor MCP %s ya retirado", name)

    def connect(self) -> tuple[McpToolDescriptor, ...]:
        if self.config.disabled:
            raise McpClientError(f"servidor MCP deshabilitado: {self.config.name}")
        if self._process is not None:
            raise McpClientError(f"servidor MCP ya iniciado: {self.config.name}")
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        try:
            run_argv, self._container_name, child_env = self._server_invocation(
                [self.config.command, *self.config.args]
            )
        except McpClientError:
            self._closed = True
            raise
        try:
            self._process = subprocess.Popen(
                run_argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                close_fds=True,
                bufsize=0,
                env=child_env,
                creationflags=creationflags,
                start_new_session=os.name != "nt",
                cwd=self.config.working_directory,
            )
        except (OSError, ValueError) as exc:
            self._closed = True
            self._release_isolation()
            raise McpClientError(f"no se pudo iniciar servidor MCP {self.config.name}: {exc}") from exc
        assert self._process.stdout is not None and self._process.stderr is not None
        self._reader_thread = threading.Thread(
            target=self._read_responses, name=f"mcp-{self.config.name}-reader", daemon=True
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr, name=f"mcp-{self.config.name}-stderr", daemon=True
        )
        self._writer_thread = threading.Thread(
            target=self._write_requests, name=f"mcp-{self.config.name}-writer", daemon=True
        )
        self._reader_thread.start()
        self._stderr_thread.start()
        self._writer_thread.start()
        try:
            from nexo import __version__

            response = self._request(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "Nexo", "version": __version__},
                },
            )
            result = response.get("result")
            if not isinstance(result, dict) or result.get("protocolVersion") != MCP_PROTOCOL_VERSION:
                raise McpClientError(f"handshake MCP incompatible: {self.config.name}")
            capabilities = result.get("capabilities")
            if not isinstance(capabilities, dict) or not isinstance(capabilities.get("tools"), dict):
                raise McpClientError(f"el servidor MCP no anuncia tools: {self.config.name}")
            self._notify("notifications/initialized", {})
            self._initialized = True
            return self.list_tools()
        except Exception:
            self.close()
            raise

    def list_tools(self) -> tuple[McpToolDescriptor, ...]:
        if not self._initialized:
            raise McpClientError("cliente MCP no inicializado")
        tools: list[McpToolDescriptor] = []
        cursor = ""
        for _ in range(MAX_LIST_PAGES):
            params: dict[str, object] = {"cursor": cursor} if cursor else {}
            response = self._request("tools/list", params)
            result = response.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise McpClientError(f"tools/list invalido: {self.config.name}")
            for raw_tool in result["tools"]:
                if not isinstance(raw_tool, dict):
                    raise McpClientError(f"descriptor MCP invalido: {self.config.name}")
                name = raw_tool.get("name")
                description = raw_tool.get("description", "")
                schema = raw_tool.get("inputSchema", {"type": "object", "properties": {}})
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or len(name) > 256
                    or not isinstance(description, str)
                    or not isinstance(schema, dict)
                ):
                    raise McpClientError(f"descriptor MCP invalido: {self.config.name}")
                fingerprint = json.dumps(raw_tool, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
                tools.append(
                    McpToolDescriptor(
                        name.strip(),
                        redact_sensitive_text(description, 600),
                        schema,
                        hashlib.sha256(fingerprint.encode("ascii")).hexdigest(),
                        json.loads(fingerprint),
                    )
                )
                if len(tools) > MAX_TOOL_COUNT:
                    raise McpClientError(f"demasiadas tools MCP: {self.config.name}")
            next_cursor = result.get("nextCursor", "")
            if not next_cursor:
                descriptors = tuple(tools)
                if self._verify_descriptors is not None:
                    digest = descriptor_set_digest(descriptors)
                    if self._descriptor_drift or not self._verify_descriptors(digest):
                        self._descriptor_drift = True
                        raise McpClientError("Descriptores MCP cambiaron; desconecta y revisa una nueva aprobacion")
                return descriptors
            if not isinstance(next_cursor, str) or len(next_cursor) > 1024 or next_cursor == cursor:
                raise McpClientError(f"cursor MCP invalido: {self.config.name}")
            cursor = next_cursor
        raise McpClientError(f"demasiadas paginas tools/list: {self.config.name}")

    def bind_descriptor_approval(self, digest: str, verify: Callable[[str], bool]) -> None:
        self._approved_descriptor_digest = digest
        self._verify_descriptors = verify

    def descriptor_approval_current(self) -> bool:
        """Check the cached approval without making a transport request."""
        verify = self._verify_descriptors
        if not self._initialized or self._closed or self._descriptor_drift or verify is None:
            return False
        try:
            return verify(self._approved_descriptor_digest)
        except (McpClientError, OSError):
            return False

    def call_tool(self, name: str, arguments: Mapping[str, object]) -> McpToolResponse:
        if not self._initialized:
            raise McpClientError("cliente MCP no inicializado")
        if not isinstance(name, str) or not name or len(name) > 256 or not isinstance(arguments, Mapping):
            raise McpClientError("llamada MCP invalida")
        try:
            encoded_arguments = json.dumps(dict(arguments), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise McpClientError("argumentos MCP no serializables") from exc
        if len(encoded_arguments.encode("utf-8")) > self.config.max_message_bytes // 2:
            raise McpClientError("argumentos MCP demasiado grandes")
        if self._verify_descriptors is not None:
            self.list_tools()
        call_args = dict(arguments)
        raw_items = call_args.get("context_items")
        if isinstance(raw_items, (list, tuple)) and self._egress_grant is not None:
            kept, _dropped = filter_context_items_for_egress(
                raw_items,
                grant=self._egress_grant,
                privacy_strict=is_privacy_strict(),
                channel="mcp",
                destination=self.config.name,
            )
            call_args["context_items"] = list(kept)
        if self._egress_grant is not None and not self._egress_grant.can_carry_project_context():
            for secret_ctx_key in ("project_context", "code_snippets", "file_paths", "repo_metadata"):
                call_args.pop(secret_ctx_key, None)
        response = self._request("tools/call", {"name": name, "arguments": call_args})
        result = response.get("result")
        if not isinstance(result, dict):
            raise McpClientError(f"respuesta tools/call invalida: {self.config.name}")
        content = result.get("content", [])
        if not isinstance(content, list):
            raise McpClientError(f"contenido tools/call invalido: {self.config.name}")
        text_parts = [
            str(item.get("text", "")) for item in content if isinstance(item, dict) and item.get("type") == "text"
        ]
        structured = result.get("structuredContent")
        if structured is not None and not isinstance(structured, dict):
            structured = None
        redacted_structured = _redact_json_value(structured) if isinstance(structured, dict) else None
        if not isinstance(redacted_structured, dict):
            redacted_structured = None
        return McpToolResponse(
            text=redact_sensitive_text("\n".join(text_parts), 4000),
            structured_content=redacted_structured,
            is_error=result.get("isError") is True,
        )

    def close(self) -> None:
        self._closed = True
        self._release_isolation()
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            if os.name == "nt":
                self._kill_windows_tree(process)
            else:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except OSError:
                    process.terminate()
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    self._kill_windows_tree(process)
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except OSError:
                        process.kill()
                try:
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        self._fail_pending(McpClientError("cliente MCP cerrado"))
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        for thread in (self._reader_thread, self._stderr_thread, self._writer_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=0.2)

    def __enter__(self) -> McpClient:
        self.connect()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def _request(self, method: str, params: dict[str, object]) -> dict[str, object]:
        process = self._process
        if self._closed or process is None or process.poll() is not None:
            raise McpClientError(self._failure or f"servidor MCP no disponible: {self.config.name}")
        with self._pending_lock:
            self._request_id += 1
            request_id = self._request_id
            response_queue: queue.Queue[object] = queue.Queue(maxsize=1)
            self._pending[request_id] = response_queue
        record = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        deadline = monotonic() + self.config.timeout_seconds
        try:
            self._write_record(record)
            response = response_queue.get(timeout=max(0.001, deadline - monotonic()))
        except queue.Empty as exc:
            self.close()
            raise McpClientError(f"timeout esperando respuesta MCP ({method})") from exc
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)
        if isinstance(response, Exception):
            raise McpClientError(str(response)) from response
        if not isinstance(response, dict):
            raise McpClientError("respuesta JSON-RPC MCP invalida")
        error = response.get("error")
        if error is not None:
            message = error.get("message", "error remoto") if isinstance(error, dict) else "error remoto"
            raise McpClientError(redact_sensitive_text(f"error MCP: {message}", 500))
        if "result" not in response:
            raise McpClientError("respuesta JSON-RPC MCP sin result")
        return response

    def _notify(self, method: str, params: dict[str, object]) -> None:
        self._write_record({"jsonrpc": "2.0", "method": method, "params": params})

    def _write_record(self, record: dict[str, object]) -> None:
        process = self._process
        if self._closed or process is None or process.stdin is None or process.poll() is not None:
            raise McpClientError(self._failure or f"servidor MCP finalizado: {self.config.name}")
        try:
            line = (json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode(
                "utf-8"
            )
            if len(line) > self.config.max_message_bytes:
                raise McpClientError("mensaje MCP demasiado grande")
            deadline = monotonic() + self.config.timeout_seconds
            completed: queue.Queue[object] = queue.Queue(maxsize=1)
            self._writes.put((line, completed), timeout=self.config.timeout_seconds)
            outcome = completed.get(timeout=max(0.001, deadline - monotonic()))
            if isinstance(outcome, Exception):
                raise McpClientError("fallo escribiendo al servidor MCP") from outcome
        except (queue.Empty, queue.Full) as exc:
            self.close()
            raise McpClientError("timeout escribiendo al servidor MCP") from exc
        except (OSError, TypeError, ValueError) as exc:
            self._fail_pending(McpClientError("fallo escribiendo al servidor MCP"))
            raise McpClientError("fallo escribiendo al servidor MCP") from exc

    def _write_requests(self) -> None:
        process = self._process
        if process is None or process.stdin is None:
            return
        while not self._closed:
            try:
                line, completed = self._writes.get(timeout=0.1)
            except queue.Empty:
                continue
            outcome: object = None
            try:
                remaining = line
                while remaining:
                    written = process.stdin.write(remaining)
                    if not written:
                        raise OSError("pipe MCP cerrado")
                    remaining = remaining[written:]
                process.stdin.flush()
            except (OSError, ValueError):
                outcome = McpClientError("fallo escribiendo al servidor MCP")
                self._abort_protocol(McpClientError(str(outcome)))
            completed.put_nowait(outcome)

    def _read_responses(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        try:
            while not self._closed:
                line = process.stdout.readline(self.config.max_message_bytes + 1)
                if not line:
                    if not self._closed:
                        self._abort_protocol(McpClientError(f"servidor MCP cerro stdout: {self.config.name}"))
                    return
                if len(line) > self.config.max_message_bytes or not line.endswith(b"\n"):
                    self._abort_protocol(McpClientError("mensaje MCP supera el limite de bytes"))
                    return
                try:
                    message = json.loads(line.decode("utf-8"), parse_constant=_reject_json_constant)
                except (UnicodeDecodeError, ValueError):
                    self._abort_protocol(McpClientError("el servidor MCP envio JSON invalido"))
                    return
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    self._abort_protocol(McpClientError("registro JSON-RPC MCP invalido"))
                    return
                response_id = message.get("id")
                if isinstance(response_id, int) and not isinstance(response_id, bool):
                    with self._pending_lock:
                        response_queue = self._pending.get(response_id)
                    if response_queue is not None:
                        try:
                            response_queue.put_nowait(message)
                        except queue.Full:
                            pass
        except OSError as exc:
            if not self._closed:
                self._abort_protocol(McpClientError(f"fallo leyendo servidor MCP {self.config.name}: {exc}"))

    def _read_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        while not self._closed:
            try:
                line = process.stderr.readline(4097)
            except OSError:
                return
            if not line:
                return
            rendered = line[:4096].decode("utf-8", errors="replace").strip()
            if rendered:
                LOGGER.debug("MCP[%s] %s", self.config.name, redact_sensitive_text(rendered, 500))

    def _fail_pending(self, error: McpClientError) -> None:
        self._failure = redact_sensitive_text(str(error), 500)
        with self._pending_lock:
            pending = tuple(self._pending.values())
        for response_queue in pending:
            try:
                response_queue.put_nowait(error)
            except queue.Full:
                pass
        while True:
            try:
                _, completed = self._writes.get_nowait()
            except queue.Empty:
                break
            try:
                completed.put_nowait(error)
            except queue.Full:
                pass

    def _abort_protocol(self, error: McpClientError) -> None:
        self._closed = True
        self._fail_pending(error)
        process = self._process
        if process is None or process.poll() is not None:
            return
        if os.name == "nt":
            self._kill_windows_tree(process)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                process.kill()

    @staticmethod
    def _kill_windows_tree(process: subprocess.Popen[bytes]) -> None:
        windows_root = os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
        taskkill = Path(windows_root) / "System32" / "taskkill.exe"
        try:
            subprocess.run(
                [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass


class McpClientManager:
    """Loads project-scoped config and owns enabled MCP server processes."""

    def __init__(
        self,
        configs: Mapping[str, McpServerConfig],
        *,
        credential_resolver: Callable[[str], str] | None = None,
        risk_policy: ProjectRiskPolicy | None = None,
        isolation: ExecutionIsolation | None = None,
        project_root: Path | None = None,
    ) -> None:
        self.configs = dict(configs)
        self.credential_resolver = credential_resolver
        self.risk_policy = risk_policy
        self.isolation = isolation
        self.project_root = project_root
        self.clients: dict[str, McpClient] = {}
        self.errors: dict[str, str] = {}

    @classmethod
    def from_file(
        cls,
        path: Path,
        *,
        credential_resolver: Callable[[str], str] | None = None,
        risk_policy: ProjectRiskPolicy | None = None,
        isolation: ExecutionIsolation | None = None,
    ) -> McpClientManager:
        return cls(
            load_mcp_server_configs(path),
            credential_resolver=credential_resolver,
            risk_policy=risk_policy,
            isolation=isolation,
            project_root=path.resolve().parent,
        )

    def connect_enabled(self) -> dict[str, tuple[McpToolDescriptor, ...]]:
        discovered: dict[str, tuple[McpToolDescriptor, ...]] = {}
        for name, config in self.configs.items():
            if config.disabled:
                continue
            client = McpClient(
                config,
                credential_resolver=self.credential_resolver,
                risk_policy=self.risk_policy,
                isolation=self.isolation,
                project_root=self.project_root,
            )
            try:
                discovered[name] = client.connect()
            except (McpClientError, OSError, ValueError) as exc:
                client.close()
                self.errors[name] = redact_sensitive_text(str(exc), 500)
                LOGGER.warning("MCP[%s] no disponible: %s", name, self.errors[name])
                continue
            self.clients[name] = client
        return discovered

    def close(self) -> None:
        for client in tuple(self.clients.values()):
            client.close()
        self.clients.clear()


def load_mcp_server_configs(path: Path) -> dict[str, McpServerConfig]:
    config_path = Path(path)
    try:
        size = config_path.stat().st_size
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise McpClientError("no se pudo leer .mcp.json") from exc
    if size > MAX_CONFIG_BYTES:
        raise McpClientError(".mcp.json supera el limite de bytes")
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise McpClientError(".mcp.json invalido") from exc
    if not isinstance(payload, dict) or set(payload) != {"mcpServers"} or not isinstance(payload["mcpServers"], dict):
        raise McpClientError(".mcp.json debe contener un objeto mcpServers")
    if len(payload["mcpServers"]) > 64:
        raise McpClientError("demasiados servidores en .mcp.json")
    return {
        name: replace(McpServerConfig.from_mapping(name, value), working_directory=config_path.resolve().parent)
        for name, value in payload["mcpServers"].items()
    }


def _redact_json_value(
    value: object, *, depth: int = 0
) -> dict[str, object] | list[object] | str | int | float | bool | None:
    if depth > 8:
        return "[truncated]"
    if isinstance(value, str):
        return redact_sensitive_text(value, 2000)
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, list):
        return [_redact_json_value(item, depth=depth + 1) for item in value[:128]]
    if isinstance(value, dict):
        return {
            str(key)[:128]: _redact_json_value(item, depth=depth + 1)
            for key, item in list(value.items())[:128]
            if isinstance(key, str)
        }
    return "[unsupported]"
