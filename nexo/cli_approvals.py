"""``nexo approvals``: bandeja, diff y decisiones humanas sobre el bridge (F7).

Reglas de seguridad:
- Un token estricto lo teclea el humano (prompt en TTY o ``--token-stdin``).
- NUNCA se acepta un token ni ``--yes`` por argv (queda en procesos/historial).
- Sin TTY y sin ``--token-stdin`` falla cerrado; nunca aprueba por defecto.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from typing import Any

from nexo.bridge import protocol
from nexo.cli_sessions import (
    EXIT_FAILED,
    EXIT_LEASE_BUSY,
    EXIT_OK,
    EXIT_USAGE,
    CliArgumentParser,
    CliBridgeContext,
    CliOperationError,
    CliUsageError,
    build_envelope,
    emit_cli_error,
    emit_cli_output,
    normalize_subcommand_argv,
    prompt_typed_confirmation,
    resolve_data_root,
)
from nexo.terminal_theme import terminal_literal

SCHEMA = "nexo.approvals/1"
USAGE = (
    "Uso: nexo approvals <list|show|approve|reject> [id] [--conversation ID] [--token-stdin] [--data-root DIR] [--json]"
)
_ACTIONS = frozenset({"list", "show", "approve", "reject"})
_VALUE_FLAGS = frozenset({"--data-root", "--conversation"})
_FORBIDDEN_TOKEN_FLAGS = frozenset(
    {
        "--token",
        "--confirmation-token",
        "--strict-token",
        "--yes",
        "-y",
    }
)


def _help_text() -> str:
    return "\n".join(
        [
            USAGE,
            "",
            "Consulta y decide aprobaciones pendientes mediante BridgeMultiplexer.",
            "",
            "Subcomandos:",
            "  list [--conversation ID]            Lista aprobaciones pendientes.",
            "  show <id> [--conversation ID]       Muestra detalle y diff unificado.",
            "  approve <id> [--token-stdin]        Aprueba tras confirmacion humana.",
            "  reject <id> [--token-stdin]         Rechaza una aprobacion pendiente.",
            "",
            "Seguridad:",
            "  El token estricto NO se acepta por linea de comandos; teclealo en el",
            "  prompt TTY o envialo por stdin con --token-stdin. Sin TTY y sin",
            "  --token-stdin, approve falla cerrado y nunca aprueba por defecto.",
            "",
            "Opciones:",
            "  --conversation ID                   Limita a una conversacion concreta.",
            "  --token-stdin                       Lee el token o 'aprobar' de una linea de stdin.",
            "  --data-root DIR                     Carpeta de datos de Nexo.",
            "  --json                              Salida JSON versionada nexo.approvals/1 (errores en stderr).",
            "  -h, --help                          Muestra esta ayuda.",
            "",
            "Codigos de salida: 0 completado, 1 fallo/no accionable, 2 uso/token requerido/incorrecto, 4 lease ocupado.",
        ]
    )


def _reject_argv_secrets(argv: list[str]) -> None:
    for item in argv:
        if item == "--":
            break
        flag = item.split("=", 1)[0]
        if flag in _FORBIDDEN_TOKEN_FLAGS:
            raise CliUsageError(
                f"El flag {flag} esta prohibido por seguridad: un token o confirmacion no se pasa por argv. "
                "Usa el prompt interactivo TTY o --token-stdin.",
                reason="argv_token_forbidden",
            )


def _build_subcommand_parser(command: str) -> argparse.ArgumentParser:
    parser = CliArgumentParser(prog=f"nexo approvals {command}", add_help=False)
    parser.add_argument("action")
    parser.add_argument("--data-root", default="")
    parser.add_argument("--conversation", default="")
    parser.add_argument("--json", action="store_true", dest="as_json")
    if command in {"show", "approve", "reject"}:
        parser.add_argument("approval_id")
        if command in {"approve", "reject"}:
            parser.add_argument("--token-stdin", action="store_true")
            parser.add_argument("extra_positionals", nargs="*")
    return parser


def _require_valid_conversation_id(raw: str) -> str:
    from nexo.conversation_scope import validate_conversation_id

    try:
        return validate_conversation_id(raw)
    except ValueError as exc:
        raise CliUsageError(str(exc), reason="usage") from None


def _item_summary_dict(item: Any) -> dict[str, Any]:
    return {
        "id": item.inbox_id or item.key,
        "source": item.source,
        "kind": item.kind,
        "summary": item.summary,
        "risk": item.risk_level or item.risk_class or "unknown",
        "created_at": item.created_at,
        "project_id": "",
        "session_id": item.conversation_id,
        "job_id": item.job_id,
        "actionable": item.source in {"jobs", "mcp"},
    }


def _collect_inbox(
    ctx: CliBridgeContext,
    *,
    target_conversation_id: str | None,
) -> tuple[Any, dict[str, dict[str, Any]], list[str], list[str], dict[str, str]]:
    from pathlib import Path

    from nexo.approvals_inbox import stable_id
    from nexo.conversation_catalog import ConversationNotFoundError
    from nexo.terminal.approvals import ApprovalTracker

    tracker = ApprovalTracker()
    raw_by_id: dict[str, dict[str, Any]] = {}
    hosted: list[str] = []
    project_cids: dict[str, str] = {}

    if target_conversation_id is not None:
        try:
            summary = ctx.catalog.get(target_conversation_id)
        except (ConversationNotFoundError, FileNotFoundError) as exc:
            raise CliOperationError(
                f"Conversacion no encontrada: {target_conversation_id}",
                exit_code=EXIT_FAILED,
                reason="not_found",
                extra={"conversation_id": target_conversation_id},
            ) from exc
        if summary.archived_at is not None:
            raise CliOperationError(
                f"La conversacion {target_conversation_id} esta archivada.",
                exit_code=EXIT_FAILED,
                reason="archived",
                extra={"conversation_id": target_conversation_id},
            )
        if ctx.is_foreign(target_conversation_id):
            raise CliOperationError(
                f"La conversacion {target_conversation_id} esta hospedada por otra superficie (lease activo); no se roba.",
                exit_code=EXIT_LEASE_BUSY,
                reason="lease_busy",
                extra={"conversation_id": target_conversation_id, "hosted_elsewhere": True},
            )
        candidates = [target_conversation_id]
    else:
        candidates = []
        for row in ctx.catalog.list(include_archived=False):
            if ctx.is_foreign(row.conversation_id):
                hosted.append(row.conversation_id)
            else:
                candidates.append(row.conversation_id)

    if not candidates or ctx.client is None:
        return tracker, raw_by_id, hosted, [], project_cids

    open_conversations: list[str] = []
    for cid in candidates:
        try:
            _, get_events = ctx.request_until(
                "conversation.get",
                conversation_id=cid,
                done=lambda evs, _rid, target=cid: any(
                    ev.get("type") == "conversation.scope" and ev.get("conversation_id") == target for ev in evs
                ),
            )
        except CliOperationError as exc:
            if exc.reason == "lease_busy" and target_conversation_id is None:
                hosted.append(cid)
                continue
            raise
        open_conversations.append(cid)
        for ev in get_events:
            if ev.get("type") == "conversation.scope" and ev.get("conversation_id") == cid:
                raw_scope = ev.get("scope")
                scope_map: Mapping[str, Any] = raw_scope if isinstance(raw_scope, Mapping) else {}
                explicit_pid = str(scope_map.get("project_id") or "")
                if explicit_pid and explicit_pid not in project_cids:
                    project_cids[explicit_pid] = cid
                raw_dir = scope_map.get("primary_working_directory") or scope_map.get("scratch_directory")
                if raw_dir:
                    derived_pid = stable_id("project", str(Path(str(raw_dir)).resolve()))
                    if derived_pid not in project_cids:
                        project_cids[derived_pid] = cid
            elif ev.get("type") == "approval":
                tracker.apply_event(ev)

    if not open_conversations:
        return tracker, raw_by_id, hosted, [], project_cids

    list_cid = open_conversations[0]

    def list_result(evs: list[dict[str, Any]], rid: str) -> dict[str, Any] | None:
        return next(
            (
                ev
                for ev in evs
                if ev.get("type") == "approval.list.result"
                and ev.get("id") == rid
                and ev.get("conversation_id") == list_cid
            ),
            None,
        )

    list_id, list_events = ctx.request_until(
        "approval.list",
        conversation_id=list_cid,
        done=lambda evs, rid: list_result(evs, rid) is not None,
    )
    list_ev = list_result(list_events, list_id)
    assert list_ev is not None
    raw_items = list_ev.get("items")
    try:
        tracker.apply_list(raw_items)
    except ValueError as exc:
        raise CliOperationError(str(exc), reason="bridge_error") from exc
    assert isinstance(raw_items, (list, tuple))
    for raw in raw_items:
        raw_by_id[raw["id"]] = dict(raw)
    return tracker, raw_by_id, hosted, open_conversations, project_cids


def _resolve_target_conversation(
    item: Any,
    raw: Mapping[str, Any],
    *,
    project_cids: Mapping[str, str],
    open_conversations: list[str],
    target_conv: str | None,
    client: Any | None,
) -> str:
    project_id = str(raw.get("project_id") or "")
    resolved = (
        str(item.conversation_id or "")
        or project_cids.get(project_id, "")
        or (target_conv or "")
        or (open_conversations[0] if open_conversations else "")
        or (str(getattr(client, "active_conversation_id", "") or "") if client is not None else "")
    )
    if not resolved:
        raise CliOperationError(
            "No hay ninguna conversacion abierta disponible para resolver la aprobacion.",
            exit_code=EXIT_FAILED,
            reason="no_conversation",
            extra={"approval_id": item.inbox_id or item.key},
        )
    return resolved


def _find_item(tracker: Any, approval_id: str) -> Any:
    for item in tracker.pending():
        if item.inbox_id == approval_id or item.key == approval_id:
            return item
    return None


def _open_item_details(
    ctx: CliBridgeContext,
    tracker: Any,
    item: Any,
    *,
    fallback_conversation_id: str,
) -> tuple[Any, dict[str, Any]]:
    from nexo.terminal.approvals import open_request

    details: dict[str, Any] = {}
    if not item.needs_open:
        return item, details
    active_cid = item.conversation_id or fallback_conversation_id
    req_type, fields = open_request(item, active_conversation_id=active_cid)
    conv_id = str(fields.pop("conversation_id", active_cid) or active_cid)
    request_id, evs = ctx.request_until(
        req_type,
        conversation_id=conv_id,
        done=lambda window, rid: any(
            ev.get("type") == "approval.action.result" and ev.get("id") == rid for ev in window
        ),
        **fields,
    )
    for ev in evs:
        if ev.get("type") == "approval":
            tracker.apply_event(ev)
        elif (
            ev.get("type") == "approval.action.result"
            and ev.get("id") == request_id
            and ev.get("conversation_id") == conv_id
        ):
            result = ev.get("result")
            if isinstance(result, Mapping):
                tracker.apply_open_result(item.key, result)
                if isinstance(result.get("details"), Mapping):
                    details = dict(result["details"])
    return tracker.get(item.key) or item, details


def _read_human_confirmation(
    item: Any,
    *,
    approve: bool,
    strict_required: bool,
    token_stdin: bool,
    show_prompt: bool = True,
) -> str:
    from nexo.terminal.approvals import matches_typed_token

    if token_stdin:
        raw_line = sys.stdin.readline()
        if not raw_line or not raw_line.strip():
            raise CliUsageError(
                "Falta token o confirmacion en stdin con --token-stdin; la aprobacion falla cerrado.",
                reason="token_required",
            )
        entered = raw_line.rstrip("\r\n")
    elif not sys.stdin.isatty():
        raise CliUsageError(
            "Sin terminal interactiva: pasa --token-stdin y envia el token estricto "
            "(o 'aprobar' si no es estricta) por stdin. Nunca aprueba por defecto.",
            reason="token_required",
        )
    else:
        if show_prompt:
            print(terminal_literal(f"Aprobacion ({item.source}/{item.kind}): {item.summary}"), file=sys.stderr)
            if item.risk_level or item.risk_class:
                print(terminal_literal(f"Riesgo: {item.risk_level or item.risk_class}"), file=sys.stderr)
            if item.files:
                print(terminal_literal(f"Archivos: {', '.join(item.files)}"), file=sys.stderr)
            if item.diff:
                print(terminal_literal(item.diff), file=sys.stderr)
        if strict_required:
            if show_prompt:
                print(terminal_literal(f"Token estricto requerido: {item.confirmation_token}"), file=sys.stderr)
            entered = (
                prompt_typed_confirmation(
                    "Teclea exactamente el token para confirmar: ",
                    show_prompt=show_prompt,
                )
                or ""
            )
            if not entered.strip():
                raise CliUsageError("Se requiere el token estricto; no se ejecuto nada.", reason="token_required")
        else:
            entered = (
                prompt_typed_confirmation(
                    "Escribe 'aprobar' para autorizar: ",
                    show_prompt=show_prompt,
                )
                or ""
            )
            if entered.strip().lower() not in {"aprobar", "approve"}:
                raise CliOperationError(
                    "Aprobacion cancelada por el usuario.", exit_code=EXIT_FAILED, reason="cancelled"
                )

    if strict_required:
        if not matches_typed_token(item, entered):
            raise CliUsageError(
                "El token proporcionado no coincide con la confirmacion estricta.", reason="token_mismatch"
            )
        return entered
    if approve and entered.strip().lower() not in {"aprobar", "approve"}:
        raise CliUsageError(
            "Confirmacion invalida por stdin; escribe 'aprobar' para autorizar.", reason="token_mismatch"
        )
    return ""


def _render_approvals_text(command: str, payload: Mapping[str, Any]) -> str:
    if command == "list":
        items = payload.get("items", [])
        hosted = payload.get("hosted_conversations", [])
        lines: list[str] = []
        if not items:
            lines.append("Sin aprobaciones pendientes.")
        else:
            lines.append(f"Aprobaciones pendientes ({len(items)}):")
            for item in items:
                mark = "" if item.get("actionable") else " [solo lectura]"
                lines.append(
                    f"- {item['id']} [{item['source']}/{item['kind']} | riesgo={item.get('risk', 'unknown')}] "
                    f"({item.get('session_id', '')}) {item.get('summary', '')}{mark}"
                )
        if hosted:
            lines.append(f"Conversaciones hospedadas en otra superficie (no tocadas): {', '.join(hosted)}")
        return "\n".join(lines)
    if command == "show":
        item = payload["item"]
        lines = [
            f"Aprobacion: {item['id']}",
            f"Origen: {item['source']} ({item['kind']}) | Conversacion: {item.get('session_id', '')}",
            f"Resumen: {item.get('summary', '')}",
            f"Riesgo: {item.get('risk_level') or item.get('risk_class') or item.get('risk') or 'unknown'}",
            f"Accionable: {'si' if item.get('actionable') else 'no'}",
        ]
        if item.get("confirm_strict"):
            lines.append(f"Token estricto a teclear: {item.get('confirmation_token', '')}")
        if item.get("files"):
            lines.append("Archivos: " + ", ".join(item["files"]))
        if item.get("diff"):
            lines.extend(["", item["diff"]])
        if item.get("note"):
            lines.append(f"Nota: {item['note']}")
        return "\n".join(lines)
    return f"Aprobacion {payload.get('approval_id', '')}: {payload.get('decision', '')}"


def run_approvals_cli(argv: list[str]) -> int:
    as_json = "--json" in argv
    if any(item in {"-h", "--help"} for item in argv):
        print(_help_text())
        return EXIT_OK

    command = "usage"
    try:
        _reject_argv_secrets(argv)
        normalized = normalize_subcommand_argv(argv, actions=_ACTIONS, value_flags=_VALUE_FLAGS)
        command = normalized[0]
        args = _build_subcommand_parser(command).parse_args(normalized)
        if command in {"approve", "reject"} and getattr(args, "extra_positionals", []):
            raise CliUsageError(
                "Por seguridad, el token no se acepta por argumentos posicionales. "
                "Usa el prompt interactivo TTY o --token-stdin.",
                reason="argv_token_forbidden",
            )
        data_root = resolve_data_root(args.data_root)
        target_conv = _require_valid_conversation_id(args.conversation) if args.conversation else None
        payload = _execute_approvals_command(command, args, data_root, target_conv)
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
    except TimeoutError as exc:
        return emit_cli_error(
            SCHEMA, command, str(exc), as_json=as_json, exit_code=EXIT_FAILED, reason="bridge_timeout"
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

    emit_cli_output(payload, as_json=as_json, text=_render_approvals_text(command, payload))
    return EXIT_OK


def _decision_result(
    request_type: str, window: list[dict[str, Any]], request_id: str, conversation_id: str
) -> dict[str, Any] | None:
    scoped = [event for event in window if event.get("conversation_id") == conversation_id]
    if request_type == "approval.action":
        return next(
            (
                event
                for event in scoped
                if event.get("type") == "approval.action.result" and event.get("id") == request_id
            ),
            None,
        )
    operation_ids = {
        event["operation_id"]
        for event in scoped
        if event.get("type") == protocol.EVT_ACK
        and event.get("id") == request_id
        and isinstance(event.get("operation_id"), str)
        and event["operation_id"]
    }
    if len(operation_ids) != 1:
        return None
    operation_id = next(iter(operation_ids))
    return next(
        (
            event
            for event in scoped
            if event.get("type") == protocol.EVT_TURN_END and event.get("turn_id") == operation_id
        ),
        None,
    )


def _decision_outcome(window: list[dict[str, Any]], terminal: dict[str, Any]) -> dict[str, Any] | None:
    return next(
        (
            event
            for event in window
            if event.get("type") == protocol.EVT_TURN_OUTCOME
            and event.get("conversation_id") == terminal.get("conversation_id")
            and event.get("turn_id") == terminal.get("turn_id")
        ),
        None,
    )


def _decision_finished(request_type: str, window: list[dict[str, Any]], request_id: str, conversation_id: str) -> bool:
    terminal = _decision_result(request_type, window, request_id, conversation_id)
    return terminal is not None and (
        request_type != "approve"
        or terminal.get("status") != protocol.TURN_OK
        or _decision_outcome(window, terminal) is not None
    )


def _confirmed_decision(
    request_type: str, window: list[dict[str, Any]], request_id: str, conversation_id: str, decision: str
) -> dict[str, Any]:
    event = _decision_result(request_type, window, request_id, conversation_id)
    if event is not None:
        if request_type == "approval.action":
            result = event.get("result")
            if isinstance(result, Mapping) and result.get("status") == decision:
                return dict(result)
        elif event.get("status") == protocol.TURN_OK and (
            request_type == "reject" or (_decision_outcome(window, event) or {}).get("outcome") == "ok"
        ):
            message = next(
                (
                    other.get("text", "")
                    for other in reversed(window)
                    if other.get("type") == protocol.EVT_MESSAGE
                    and other.get("conversation_id") == conversation_id
                    and other.get("turn_id") == event["turn_id"]
                ),
                "",
            )
            return {"status": decision, "turn_status": protocol.TURN_OK, "message": message}
    raise CliOperationError(
        "El bridge no confirmo el resultado de la decision.",
        exit_code=EXIT_FAILED,
        reason="decision_unconfirmed",
    )


def _execute_approvals_command(
    command: str,
    args: argparse.Namespace,
    data_root: Any,
    target_conv: str | None,
) -> dict[str, Any]:
    from nexo.terminal.approvals import SOURCE_TOOLS, decision_request, needs_typed_token

    with CliBridgeContext(data_root) as ctx:
        tracker, raw_by_id, hosted, open_conversations, project_cids = _collect_inbox(
            ctx, target_conversation_id=target_conv
        )

        if command == "list":
            rows = []
            for item in tracker.pending():
                raw = raw_by_id.get(item.inbox_id, {})
                row = _item_summary_dict(item)
                if raw:
                    row["project_id"] = str(raw.get("project_id") or "")
                    row["created_at"] = str(raw.get("created_at") or row["created_at"])
                rows.append(row)
            return build_envelope(
                SCHEMA,
                "list",
                ok=True,
                exit_code=EXIT_OK,
                count=len(rows),
                items=rows,
                hosted_conversations=hosted,
            )

        approval_id = str(args.approval_id).strip()
        if not approval_id:
            raise CliUsageError("Falta el identificador de aprobacion.", reason="usage")
        item = _find_item(tracker, approval_id)
        if item is None:
            if not open_conversations and hosted and target_conv is None:
                raise CliOperationError(
                    "Todas las conversaciones activas estan hospedadas por otra superficie (lease activo); no se roban.",
                    exit_code=EXIT_LEASE_BUSY,
                    reason="lease_busy",
                    extra={
                        "approval_id": approval_id,
                        "hosted_conversations": hosted,
                        "hosted_elsewhere": True,
                    },
                )
            raise CliOperationError(
                f"Aprobacion no encontrada o ya resuelta: {approval_id}",
                exit_code=EXIT_FAILED,
                reason="not_found",
                extra={"approval_id": approval_id},
            )

        raw = raw_by_id.get(item.inbox_id, {})
        target_cid = _resolve_target_conversation(
            item,
            raw,
            project_cids=project_cids,
            open_conversations=open_conversations,
            target_conv=target_conv,
            client=ctx.client,
        )

        if command == "show":
            if ctx.client is not None and item.inbox_id:
                ctx.request_until(
                    "approval.get",
                    conversation_id=target_cid,
                    approval_id=item.inbox_id,
                    done=lambda evs, rid: any(
                        ev.get("type") == "approval.get.result" and ev.get("id") == rid for ev in evs
                    ),
                )
            item, details = _open_item_details(ctx, tracker, item, fallback_conversation_id=target_cid)
            item_payload = {
                **_item_summary_dict(item),
                "project_id": str(raw.get("project_id") or ""),
                "turn_id": item.turn_id,
                "risk_level": item.risk_level,
                "risk_reason": item.risk_reason,
                "risk_class": item.risk_class,
                "files": list(item.files),
                "diff": item.diff,
                "egress": item.egress,
                "confirm_strict": item.confirm_strict,
                "confirmation_token": item.confirmation_token,
                "note": item.note,
                "details": details,
            }
            return build_envelope(SCHEMA, "show", ok=True, exit_code=EXIT_OK, item=item_payload)

        # command in {"approve", "reject"}
        approve = command == "approve"
        if item.source == SOURCE_TOOLS:
            raise CliOperationError(
                item.note or "Pendiente de otra superficie: no se puede decidir desde la terminal.",
                exit_code=EXIT_FAILED,
                reason="not_actionable",
                extra={"approval_id": approval_id, "source": item.source},
            )
        item, _ = _open_item_details(ctx, tracker, item, fallback_conversation_id=target_cid)
        if not item.decidable:
            raise CliOperationError(
                item.note or "Sin identidad suficiente para decidir la aprobacion.",
                exit_code=EXIT_FAILED,
                reason="not_actionable",
                extra={"approval_id": approval_id, "source": item.source},
            )

        strict_required = needs_typed_token(item, approve=approve)
        typed_token = ""
        if approve or strict_required:
            typed_token = _read_human_confirmation(
                item,
                approve=approve,
                strict_required=strict_required,
                token_stdin=bool(args.token_stdin),
                show_prompt=not bool(args.as_json),
            )

        req_type, fields = decision_request(
            item,
            approve=approve,
            typed_token=typed_token,
            active_conversation_id=target_cid,
        )
        conv_id = str(fields.pop("conversation_id", target_cid) or target_cid)
        assert ctx.client is not None
        decision = "approved" if approve else "rejected"
        try:
            request_id, evs = ctx.request_until(
                req_type,
                conversation_id=conv_id,
                timeout=15.0 if req_type == "approval.action" else 30.0,
                done=lambda window, rid: _decision_finished(req_type, window, rid, conv_id),
                **fields,
            )
        except TimeoutError as exc:
            raise CliOperationError(str(exc), exit_code=EXIT_FAILED, reason="decision_unconfirmed") from exc
        result_payload = _confirmed_decision(req_type, evs, request_id, conv_id, decision)

        return build_envelope(
            SCHEMA,
            command,
            ok=True,
            exit_code=EXIT_OK,
            approval_id=item.inbox_id or approval_id,
            decision=decision,
            source=item.source,
            conversation_id=item.conversation_id or conv_id,
            result=result_payload,
        )
