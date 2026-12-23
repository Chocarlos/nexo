"""``nexo sessions`` y soporte compartido de bridge/JSON para subcomandos CLI (F7).

Reutiliza ``BridgeMultiplexer``, ``TerminalBridgeClient``, ``TerminalLifecycleAdapter``
y ``LeasedEngineFactory`` sin duplicar logica ni robar leases de otra superficie.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from nexo.redaction import redact_sensitive_text
from nexo.terminal_theme import terminal_literal

SCHEMA = "nexo.sessions/1"
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_LEASE_BUSY = 4

_RETIRED_FLAGS: dict[str, str] = {
    "--session": "El flag --session fue retirado; pasa el id como argumento posicional o usa --conversation.",
    "--session-id": "El flag --session-id fue retirado; pasa el id como argumento posicional o usa --conversation.",
    "--force": 'El flag --force fue retirado; usa --yes o --confirm "borrar <id>".',
    "-f": 'El flag -f fue retirado; usa --yes o --confirm "borrar <id>".',
}
_VALUE_FLAGS = frozenset({"--data-root", "--title", "--confirm", "--limit", "--before"})
_SWITCH_FLAGS = frozenset({"--json", "--archived", "--all", "--yes", "-h", "--help"})
_ACTIONS = frozenset({"list", "show", "new", "rename", "archive", "restore", "delete"})

USAGE = "Uso: nexo sessions <list|show|new|rename|archive|restore|delete> [args] [--data-root DIR] [--json]"


class CliUsageError(ValueError):
    """Error de invocacion o confirmacion CLI (mapea a codigo 2)."""

    def __init__(self, message: str, *, reason: str = "usage") -> None:
        super().__init__(message)
        self.reason = reason


class CliOperationError(RuntimeError):
    """Error operacional del bridge o recurso (codigo 1 o 4 si hay lease ajeno)."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = EXIT_FAILED,
        reason: str = "bridge_error",
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.reason = reason
        self.extra = dict(extra or {})


class CliArgumentParser(argparse.ArgumentParser):
    """Parser ``argparse`` que lanza ``CliUsageError`` en vez de imprimir a texto fijo."""

    def error(self, message: str) -> NoReturn:
        raise CliUsageError(message, reason="usage")


def build_envelope(
    schema: str,
    command: str,
    *,
    ok: bool,
    exit_code: int,
    reason: str = "",
    error: str = "",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "schema": schema,
        "command": command,
        "ok": ok,
        "status": "ok" if ok else "error",
        "exit_code": exit_code,
        "reason": reason,
        "error": error,
        **extra,
    }


def emit_cli_output(
    payload: Mapping[str, Any],
    *,
    as_json: bool,
    text: str,
    is_error: bool = False,
) -> None:
    stream = sys.stderr if is_error else sys.stdout
    if as_json:
        print(json.dumps(dict(payload), ensure_ascii=False, indent=2), file=stream)
    elif text:
        print(terminal_literal(text), file=stream)


def emit_cli_error(
    schema: str,
    command: str,
    message: str,
    *,
    as_json: bool,
    exit_code: int,
    reason: str,
    usage: str = "",
    **extra: Any,
) -> int:
    safe_message = redact_sensitive_text(message, 1000)
    payload = build_envelope(
        schema,
        command,
        ok=False,
        exit_code=exit_code,
        reason=reason,
        error=safe_message,
        **extra,
    )
    text_lines = [f"Error: {safe_message}"]
    if usage and exit_code == EXIT_USAGE:
        text_lines.append(usage)
    emit_cli_output(payload, as_json=as_json, text="\n".join(text_lines), is_error=True)
    return exit_code


def resolve_data_root(raw: str | Path | None) -> Path:
    if raw is not None and str(raw).strip():
        return Path(raw).expanduser().resolve()
    from nexo.platform_paths import default_nexo_data_dir

    return default_nexo_data_dir().expanduser().resolve()


def normalize_subcommand_argv(
    argv: list[str],
    *,
    actions: frozenset[str],
    value_flags: frozenset[str],
    retired_flags: Mapping[str, str] | None = None,
) -> list[str]:
    """Valida flags retirados y permite flags antes o despues del subcomando."""
    retired = retired_flags or {}
    for item in argv:
        if item == "--":
            break
        flag_name = item.split("=", 1)[0]
        if flag_name in retired:
            raise CliUsageError(retired[flag_name], reason="retired_flag")

    action_index: int | None = None
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--":
            break
        flag_name = item.split("=", 1)[0]
        if item in value_flags:
            index += 2
            continue
        if flag_name in value_flags and "=" in item:
            index += 1
            continue
        if item.startswith("-"):
            index += 1
            continue
        if item in actions:
            action_index = index
            break
        raise CliUsageError(f"Subcomando desconocido: {item}.", reason="usage")

    if action_index is None:
        raise CliUsageError("Falta el subcomando.", reason="usage")
    if action_index == 0:
        return list(argv)
    return [argv[action_index], *argv[:action_index], *argv[action_index + 1 :]]


def is_lease_busy_message(message: str) -> bool:
    lowered = str(message or "").lower()
    return "conversationleasebusy" in lowered or "abierta en otra instancia" in lowered


def prompt_typed_confirmation(prompt_text: str, *, show_prompt: bool = True) -> str | None:
    try:
        if show_prompt:
            print(terminal_literal(prompt_text), end="", file=sys.stderr, flush=True)
        return input()
    except (EOFError, KeyboardInterrupt):
        return None


def confirm_destructive_action(
    *,
    warning_text: str,
    expected_token: str,
    yes_flag: bool,
    confirm_value: str | None,
    without_tty_hint: str,
    show_prompt: bool = True,
) -> None:
    """Exige confirmacion explicita y destructiva; falla cerrado sin TTY y sin bandera."""
    if confirm_value is not None:
        if confirm_value.strip() != expected_token:
            raise CliUsageError(
                f"Confirmacion incorrecta; escribe exactamente '{expected_token}'.",
                reason="confirmation_required",
            )
        return
    if yes_flag:
        return
    if not sys.stdin.isatty():
        raise CliUsageError(without_tty_hint, reason="confirmation_required")
    if show_prompt:
        print(terminal_literal(warning_text), file=sys.stderr, flush=True)
    typed = prompt_typed_confirmation(
        f"Escribe exactamente '{expected_token}' para continuar: ",
        show_prompt=show_prompt,
    )
    if typed is None or typed.strip() != expected_token:
        raise CliOperationError("Operacion cancelada por el usuario.", exit_code=EXIT_FAILED, reason="cancelled")


class _LazyModelSettingsPort:
    """Adapta ``ConversationModelSettingsAdapter`` sobre demanda sin arrancar un engine extra."""

    def __init__(self, scope_store: Any) -> None:
        self._scope_store = scope_store
        self._adapter: Any = None
        self._lock = threading.RLock()

    def _for_engine(self, engine: Any) -> Any:
        from nexo.bridge.production_services import ConversationModelSettingsAdapter
        from nexo.model_inventory import ModelInventoryService
        from nexo.model_targets import ConversationModelSettingsService
        from nexo.models import is_cloud_egress_profile

        provider_registry = getattr(engine, "provider_registry", None)
        model_registry = getattr(engine, "model_registry", None)
        settings = getattr(engine, "settings", None)
        ollama_client = getattr(engine, "client", None)
        if provider_registry is None or model_registry is None or settings is None or ollama_client is None:
            return None
        with self._lock:
            if self._adapter is None:
                inventory = ModelInventoryService(
                    settings=settings,
                    model_registry=model_registry,
                    provider_registry=provider_registry,
                    ollama_client=ollama_client,
                    cloud_contact_policy=lambda profile: not is_cloud_egress_profile(profile),
                )
                self._adapter = ConversationModelSettingsAdapter(
                    inventory,
                    ConversationModelSettingsService(inventory),
                    self._scope_store,
                )
            return self._adapter

    def sync_engine(self, engine: object, scope: Any) -> None:
        adapter = self._for_engine(engine)
        if adapter is not None:
            adapter.sync_engine(engine, scope)

    def list_models(self, scope: Any) -> Any:
        if self._adapter is None:
            return ()
        return self._adapter.list_models(scope)

    def set_model(self, scope: Any, model_id: str) -> Any:
        if self._adapter is None:
            raise RuntimeError("Inventario de modelos no inicializado")
        return self._adapter.set_model(scope, model_id)

    def set_effort(self, scope: Any, effort: Any) -> Any:
        if self._adapter is None:
            raise RuntimeError("Inventario de modelos no inicializado")
        return self._adapter.set_effort(scope, effort)


@dataclass
class CliBridgeContext:
    """Cliente in-process de ``BridgeMultiplexer`` compartido por la CLI no interactiva."""

    data_root: Path
    scope_store: Any
    catalog: Any
    lifecycle: Any
    engine_factory: Any
    client: Any | None
    multiplexer: Any | None

    def __init__(
        self,
        data_root: Path,
        *,
        initial_conversation_id: str | None = None,
        workspace: str | None = None,
        start_multiplexer: bool = True,
    ) -> None:
        from nexo.bridge import _build_engine_factory
        from nexo.bridge.leased_engines import LeasedEngineFactory
        from nexo.bridge.multiplexer import BridgeMultiplexer, SharedWorkspaceLockAuthority
        from nexo.bridge.production_services import (
            ConversationAttachmentServiceAdapter,
            PublicCommandCatalogAdapter,
        )
        from nexo.bridge.runtime_approvals import DurableRuntimeApprovalAdapter
        from nexo.bridge.service_ports import MemoryBridgeStatePort
        from nexo.conversation_catalog import ConversationCatalog
        from nexo.conversation_scope import ConversationScopeStore
        from nexo.terminal.bridge_client import TerminalBridgeClient, _Started
        from nexo.terminal.lifecycle import TerminalLifecycleAdapter

        self.data_root = data_root
        self.scope_store = ConversationScopeStore(data_root)
        self.catalog = ConversationCatalog(self.scope_store)
        self.lifecycle = TerminalLifecycleAdapter(self.catalog, data_root / "terminal")
        self._cond = threading.Condition()
        self._events: list[dict[str, Any]] = []
        self.multiplexer = None
        self.client = None

        summaries = self.catalog.list(include_archived=True)
        available = [row.conversation_id for row in summaries if row.archived_at is None]
        bootstrap_id = initial_conversation_id or (available[0] if available else "cli-default")
        self._leased_factory = LeasedEngineFactory(
            _build_engine_factory(
                workspace,
                data_root=str(data_root),
                working_directory=None,
                bootstrap_conversation_id=bootstrap_id,
            ),
            data_root,
        )
        self.engine_factory = self._leased_factory

        chosen_initial = initial_conversation_id or self._pick_initial(available)
        if not start_multiplexer or not available or chosen_initial is None:
            return

        if chosen_initial not in available:
            chosen_initial = self._pick_initial(available) or available[0]

        def factory(emit: Callable[[dict[str, Any]], None]) -> _Started:
            mux = BridgeMultiplexer(
                self._leased_factory,
                emit,
                initial_conversation_id=chosen_initial,
                state_port=MemoryBridgeStatePort(),
                lifecycle=self.lifecycle,
                attachments=ConversationAttachmentServiceAdapter(self.scope_store),
                model_settings=_LazyModelSettingsPort(self.scope_store),
                commands=PublicCommandCatalogAdapter(),
                runtime_approvals=DurableRuntimeApprovalAdapter(),
                workspace_authority=SharedWorkspaceLockAuthority(data_root),
                defer_engine_creation=True,
                mission_conductor_default=False,
            )
            self.multiplexer = mux
            return _Started(mux, None)

        self.client = TerminalBridgeClient(factory, self._on_event)

    def _pick_initial(self, available: list[str]) -> str | None:
        if not available:
            return None
        unleased = [cid for cid in available if not self.is_foreign(cid)]
        candidates = unleased or available
        preferred = self.lifecycle.get_active_conversation_id()
        if preferred in candidates:
            return preferred
        return candidates[0]

    def __enter__(self) -> CliBridgeContext:
        if self.client is not None:
            self.client.start()
            self.client.wait_ready(timeout=15.0)
            self.wait_for(lambda evs: any(ev.get("type") == "ready" for ev in evs), timeout=10.0)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self.client is not None:
            self.client.close(timeout=10.0)
        if self._leased_factory is not None:
            self._leased_factory.close_unused()

    def _on_event(self, event: dict[str, Any]) -> None:
        with self._cond:
            self._events.append(event)
            self._cond.notify_all()

    def is_foreign(self, conversation_id: str) -> bool:
        return bool(self._leased_factory.is_foreign(conversation_id))

    def event_cursor(self) -> int:
        with self._cond:
            return len(self._events)

    def events_since(self, cursor: int) -> list[dict[str, Any]]:
        with self._cond:
            return list(self._events[cursor:])

    def wait_for(
        self,
        predicate: Callable[[list[dict[str, Any]]], bool],
        *,
        cursor: int = 0,
        timeout: float = 15.0,
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + max(0.1, timeout)
        with self._cond:
            while True:
                window = list(self._events[cursor:])
                if predicate(window):
                    return window
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Tiempo de espera agotado esperando respuesta del bridge")
                self._cond.wait(min(0.05, remaining))

    def request_until(
        self,
        request_type: str,
        *,
        conversation_id: str | None = None,
        done: Callable[[list[dict[str, Any]], str], bool],
        timeout: float = 15.0,
        **fields: Any,
    ) -> tuple[str, list[dict[str, Any]]]:
        assert self.client is not None
        cursor = self.event_cursor()
        payload = dict(fields)
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        request_id = self.client.send(request_type, **payload)

        def finished(window: list[dict[str, Any]]) -> bool:
            for ev in window:
                if _matches_error(ev, request_id, conversation_id):
                    return True
            return done(window, request_id)

        window = self.wait_for(finished, cursor=cursor, timeout=timeout)
        for ev in window:
            if _matches_error(ev, request_id, conversation_id):
                message = str(ev.get("message") or "Error del bridge")
                if is_lease_busy_message(message):
                    raise CliOperationError(
                        message,
                        exit_code=EXIT_LEASE_BUSY,
                        reason="lease_busy",
                        extra={"conversation_id": conversation_id, "hosted_elsewhere": True},
                    )
                raise CliOperationError(message, exit_code=EXIT_FAILED, reason="bridge_error")
        return request_id, window


def _matches_error(event: Mapping[str, Any], request_id: str, conversation_id: str | None) -> bool:
    if event.get("type") not in {"error", "busy"}:
        return False
    if event.get("id") == request_id:
        return True
    if event.get("id") is None:
        if conversation_id is not None and event.get("conversation_id") == conversation_id:
            return True
        if event.get("conversation_id") is None:
            return True
    return False


def _help_text() -> str:
    return "\n".join(
        [
            USAGE,
            "",
            "Gestiona conversaciones mediante el catalogo y bridge compartidos.",
            "",
            "Subcomandos:",
            "  list [--archived | --all]           Lista conversaciones (por defecto solo activas).",
            "  show <id> [--limit N] [--before ID] Muestra metadata, scope e historial paginado.",
            "  new [--title TITULO]                Crea una conversacion nueva.",
            "  rename <id> <titulo>                Renombra una conversacion.",
            "  archive <id>                        Archiva una conversacion conservando historial.",
            "  restore <id>                        Restaura una conversacion archivada.",
            "  delete <id> [--yes | --confirm TXT] Elimina definitivamente historial y adjuntos.",
            "",
            "Opciones:",
            "  --data-root DIR                     Carpeta de datos de Nexo.",
            "  --json                              Salida JSON versionada nexo.sessions/1 (errores en stderr).",
            "  --yes                               Confirma borrado definitivo sin terminal interactiva.",
            '  --confirm "borrar <id>"             Token explicito de confirmacion para borrado.',
            "  -h, --help                          Muestra esta ayuda.",
            "",
            "Codigos de salida: 0 completado, 1 fallo o no encontrado, 2 uso o falta confirmacion, 4 lease ocupado.",
        ]
    )


def _build_subcommand_parser(command: str) -> argparse.ArgumentParser:
    parser = CliArgumentParser(prog=f"nexo sessions {command}", add_help=False)
    parser.add_argument("action")
    parser.add_argument("--data-root", default="")
    parser.add_argument("--json", action="store_true", dest="as_json")
    if command == "list":
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--archived", action="store_true")
        group.add_argument("--all", action="store_true")
    elif command == "show":
        parser.add_argument("conversation_id")
        parser.add_argument("--limit", type=int, default=30)
        parser.add_argument("--before", default="")
    elif command == "new":
        parser.add_argument("--title", default="")
    elif command == "rename":
        parser.add_argument("conversation_id")
        parser.add_argument("title", nargs="+")
    elif command in {"archive", "restore"}:
        parser.add_argument("conversation_id")
    elif command == "delete":
        parser.add_argument("conversation_id")
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--yes", action="store_true")
        group.add_argument("--confirm", default=None)
    return parser


def _require_valid_conversation_id(raw: str) -> str:
    from nexo.conversation_scope import validate_conversation_id

    try:
        return validate_conversation_id(raw)
    except ValueError as exc:
        raise CliUsageError(str(exc), reason="usage") from None


def _summary_row(raw: Mapping[str, Any], *, hosted: bool) -> dict[str, Any]:
    return {**raw, "hosted_elsewhere": hosted}


def _render_sessions_text(command: str, payload: Mapping[str, Any]) -> str:
    if command == "list":
        rows = payload.get("conversations", [])
        if not rows:
            return "Sin conversaciones."
        lines = [f"Conversaciones ({len(rows)}):"]
        active = payload.get("active_conversation_id")
        for row in rows:
            cid = row["conversation_id"]
            marks = []
            if cid == active:
                marks.append("activa")
            if row.get("archived_at"):
                marks.append("archivada")
            if row.get("hosted_elsewhere"):
                marks.append("hospedada en otra superficie")
            suffix = f" [{', '.join(marks)}]" if marks else ""
            lines.append(f"- {cid}: {row.get('title', '')} ({row.get('runtime_status', '')}){suffix}")
        return "\n".join(lines)
    if command == "show":
        conv = payload["conversation"]
        lines = [
            f"Conversacion: {conv['conversation_id']}",
            f"Titulo: {conv.get('title', '')}",
            f"Estado: {conv.get('runtime_status', '')}",
            f"Modelo: {conv.get('model_target_id', '')} | Esfuerzo: {conv.get('reasoning_effort', '')}",
        ]
        messages = payload.get("history", {}).get("messages", [])
        lines.append(f"Mensajes ({len(messages)}):")
        for msg in messages:
            lines.append(f"  {msg.get('role', '')}> {msg.get('content', '')}")
        return "\n".join(lines)
    if command == "delete":
        return f"Conversacion eliminada: {payload.get('conversation_id', '')}"
    conv = payload["conversation"]
    return f"Conversacion ({command}): {conv['conversation_id']} - {conv.get('title', '')}"


def run_sessions_cli(argv: list[str]) -> int:
    as_json = "--json" in argv
    if any(item in {"-h", "--help"} for item in argv):
        print(_help_text())
        return EXIT_OK

    command = "usage"
    try:
        normalized = normalize_subcommand_argv(
            argv,
            actions=_ACTIONS,
            value_flags=_VALUE_FLAGS,
            retired_flags=_RETIRED_FLAGS,
        )
        command = normalized[0]
        args = _build_subcommand_parser(command).parse_args(normalized)
        data_root = resolve_data_root(args.data_root)
        payload = _execute_sessions_command(command, args, data_root)
    except CliUsageError as exc:
        return emit_cli_error(
            SCHEMA,
            command if command in _ACTIONS else "usage",
            str(exc),
            as_json=as_json,
            exit_code=EXIT_USAGE,
            reason=exc.reason,
            usage=USAGE,
        )
    except CliOperationError as exc:
        return emit_cli_error(
            SCHEMA,
            command,
            str(exc),
            as_json=as_json,
            exit_code=exc.exit_code,
            reason=exc.reason,
            **exc.extra,
        )

    emit_cli_output(payload, as_json=as_json, text=_render_sessions_text(command, payload))
    return EXIT_OK


def _execute_sessions_command(command: str, args: argparse.Namespace, data_root: Path) -> dict[str, Any]:
    from nexo.conversation_catalog import ConversationConflictError, ConversationNotFoundError

    if command == "list":
        with CliBridgeContext(data_root, start_multiplexer=False) as ctx:
            summaries = ctx.catalog.list(include_archived=True)
            mode = "archived" if args.archived else "all" if args.all else "active"
            filtered = [
                row
                for row in summaries
                if mode == "all"
                or (mode == "archived" and row.archived_at is not None)
                or (mode == "active" and row.archived_at is None)
            ]
            rows = [_summary_row(row.to_dict(), hosted=ctx.is_foreign(row.conversation_id)) for row in filtered]
            return build_envelope(
                SCHEMA,
                "list",
                ok=True,
                exit_code=EXIT_OK,
                active_conversation_id=ctx.lifecycle.get_active_conversation_id(),
                filter=mode,
                count=len(rows),
                conversations=rows,
            )

    if command == "new":
        title = str(args.title or "").strip()
        with CliBridgeContext(data_root) as ctx:
            if ctx.client is None:
                summary = ctx.lifecycle.create(title=title, activate=True)
                conv = _summary_row(summary.to_dict(), hosted=False)
            else:
                _, events = ctx.request_until(
                    "conversation.create",
                    title=title,
                    done=lambda evs, _rid: any(
                        ev.get("type") == "conversation.changed" and ev.get("change") == "created" for ev in evs
                    ),
                )
                created_ev = next(
                    ev for ev in events if ev.get("type") == "conversation.changed" and ev.get("change") == "created"
                )
                conv = _summary_row(created_ev["conversation"], hosted=False)
            return build_envelope(SCHEMA, "new", ok=True, exit_code=EXIT_OK, conversation=conv)

    cid = _require_valid_conversation_id(args.conversation_id)
    with CliBridgeContext(data_root) as ctx:
        try:
            current = ctx.catalog.get(cid)
        except (ConversationNotFoundError, FileNotFoundError) as exc:
            raise CliOperationError(
                f"Conversacion no encontrada: {cid}",
                exit_code=EXIT_FAILED,
                reason="not_found",
                extra={"conversation_id": cid, "hosted_elsewhere": False},
            ) from exc
        except ConversationConflictError as exc:
            raise CliOperationError(str(exc), exit_code=EXIT_FAILED, reason="conflict") from exc

        if ctx.is_foreign(cid):
            raise CliOperationError(
                f"La conversacion {cid} esta hospedada por otra superficie (lease activo); no se roba.",
                exit_code=EXIT_LEASE_BUSY,
                reason="lease_busy",
                extra={"conversation_id": cid, "hosted_elsewhere": True},
            )

        if command == "show":
            if current.archived_at is not None:
                scope_dict = ctx.scope_store.load(cid).to_dict()
                return build_envelope(
                    SCHEMA,
                    "show",
                    ok=True,
                    exit_code=EXIT_OK,
                    conversation=_summary_row(current.to_dict(), hosted=False),
                    scope=scope_dict,
                    history={"messages": [], "generation": "", "has_more": False, "next_before": None},
                )
            _, events = ctx.request_until(
                "conversation.get",
                conversation_id=cid,
                done=lambda evs, _rid: (
                    any(ev.get("type") == "conversation.scope" and ev.get("conversation_id") == cid for ev in evs)
                    and any(
                        ev.get("type") in {"conversation.history.page", "conversation.history"}
                        and ev.get("conversation_id") == cid
                        for ev in evs
                    )
                ),
            )
            scope_ev = next(
                ev for ev in events if ev.get("type") == "conversation.scope" and ev.get("conversation_id") == cid
            )
            page_ev = next(
                (
                    ev
                    for ev in events
                    if ev.get("type") == "conversation.history.page" and ev.get("conversation_id") == cid
                ),
                None,
            )
            if args.before or args.limit != 30:
                limit = max(1, min(int(args.limit), 200))
                _, hist_events = ctx.request_until(
                    "conversation.history.get",
                    conversation_id=cid,
                    before=args.before or None,
                    limit=limit,
                    done=lambda evs, rid: any(
                        ev.get("type") == "conversation.history.page" and ev.get("id") == rid for ev in evs
                    ),
                )
                page_ev = next(ev for ev in hist_events if ev.get("type") == "conversation.history.page")
            if page_ev is not None:
                history = {
                    "messages": page_ev.get("messages", []),
                    "generation": page_ev.get("generation", ""),
                    "has_more": bool(page_ev.get("has_more")),
                    "next_before": page_ev.get("next_before"),
                }
            else:
                legacy_ev = next(
                    ev for ev in events if ev.get("type") == "conversation.history" and ev.get("conversation_id") == cid
                )
                history = {
                    "messages": legacy_ev.get("messages", []),
                    "generation": "",
                    "has_more": False,
                    "next_before": None,
                }
            return build_envelope(
                SCHEMA,
                "show",
                ok=True,
                exit_code=EXIT_OK,
                conversation=_summary_row(current.to_dict(), hosted=False),
                scope=scope_ev.get("scope", {}),
                history=history,
            )

        if command == "rename":
            title = " ".join(args.title).strip()
            if not title:
                raise CliUsageError("El nuevo titulo no puede estar vacio.", reason="usage")
            if ctx.client is None:
                with ctx.engine_factory.guard(cid):
                    updated = ctx.lifecycle.rename(cid, title)
                conv = _summary_row(updated.to_dict(), hosted=False)
            else:
                _, events = ctx.request_until(
                    "conversation.rename",
                    conversation_id=cid,
                    title=title,
                    done=lambda evs, _rid: any(
                        ev.get("type") == "conversation.changed" and ev.get("change") == "rename" for ev in evs
                    ),
                )
                ev = next(e for e in events if e.get("type") == "conversation.changed" and e.get("change") == "rename")
                conv = _summary_row(ev["conversation"], hosted=False)
            return build_envelope(SCHEMA, "rename", ok=True, exit_code=EXIT_OK, conversation=conv)

        if command == "archive":
            if ctx.client is None:
                with ctx.engine_factory.guard(cid):
                    updated = ctx.lifecycle.archive(cid)
                conv = _summary_row(updated.to_dict(), hosted=False)
            else:
                _, events = ctx.request_until(
                    "conversation.archive",
                    conversation_id=cid,
                    done=lambda evs, _rid: any(
                        ev.get("type") == "conversation.changed" and ev.get("change") == "archive" for ev in evs
                    ),
                )
                ev = next(e for e in events if e.get("type") == "conversation.changed" and e.get("change") == "archive")
                conv = _summary_row(ev["conversation"], hosted=False)
            return build_envelope(SCHEMA, "archive", ok=True, exit_code=EXIT_OK, conversation=conv)

        if command == "restore":
            if ctx.client is None:
                with ctx.engine_factory.guard(cid):
                    updated = ctx.lifecycle.restore(cid)
                conv = _summary_row(updated.to_dict(), hosted=False)
            else:
                _, events = ctx.request_until(
                    "conversation.restore",
                    conversation_id=cid,
                    done=lambda evs, _rid: any(
                        ev.get("type") == "conversation.changed" and ev.get("change") == "restore" for ev in evs
                    ),
                )
                ev = next(e for e in events if e.get("type") == "conversation.changed" and e.get("change") == "restore")
                conv = _summary_row(ev["conversation"], hosted=False)
            return build_envelope(SCHEMA, "restore", ok=True, exit_code=EXIT_OK, conversation=conv)

        # command == "delete"
        token = f"borrar {cid}"
        confirm_destructive_action(
            warning_text=f"ATENCION: se borraran definitivamente el historial, adjuntos y datos de trabajo de {cid}.",
            expected_token=token,
            yes_flag=bool(args.yes),
            confirm_value=args.confirm,
            without_tty_hint=(
                f"Se requiere confirmacion para borrar {cid}. Sin terminal interactiva, "
                f'pasa --yes o --confirm "{token}".'
            ),
            show_prompt=not bool(args.as_json),
        )
        if ctx.client is None:
            with ctx.engine_factory.guard(cid):
                ctx.lifecycle.delete(cid, confirmed=True, expected_updated_at=current.updated_at)
        else:
            ctx.request_until(
                "conversation.delete",
                conversation_id=cid,
                confirmation=token,
                expected_updated_at=current.updated_at,
                done=lambda evs, _rid: any(
                    ev.get("type") == "conversation.deleted" and ev.get("conversation_id") == cid for ev in evs
                ),
            )
        return build_envelope(
            SCHEMA,
            "delete",
            ok=True,
            exit_code=EXIT_OK,
            deleted=True,
            conversation_id=cid,
        )
