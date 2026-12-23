"""``nexo exec``: un turno sin interaccion con salida estable (bloque 4).

    nexo exec "<objetivo>" [--workspace DIR] [--mode MODO] [--effort NIVEL]
              [--permission ask|accept_edits|automatic] [--web off|docs|todo] [--timeout S]
              [--model OBJETIVO] [--data-root DIR] [--json]

Codigos de salida: 0 completado, 1 fallo (incluye timeout), 2 requiere aprobacion, 3 error de
uso o de entorno. Con ``--json`` stdout contiene SOLO un JSON ``nexo.exec/1`` (tambien ante
errores de uso); el progreso va a stderr. Sin ``--json`` stdout es un resumen legible.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from time import perf_counter
from typing import Any

from nexo.contracts import ProgressUpdate
from nexo.conversation_scope import NETWORK_ACCESS_LEVELS
from nexo.headless_turn import (
    DEFAULT_EFFORT,
    DEFAULT_NETWORK_ACCESS,
    DEFAULT_PERMISSION,
    DEFAULT_TIMEOUT_SECONDS,
    EFFORTS,
    EXIT_COMPLETED,
    EXIT_FAILED,
    EXIT_NEEDS_APPROVAL,
    EXIT_USAGE,
    MODES,
    PERMISSIONS,
    SCHEMA,
    HeadlessToolCall,
    HeadlessTurnResult,
    _egress_policy_snapshot,
    _Meter,
    _meter_model_calls,
    _model_unavailable,
    _tool_call,
    _validation,
    run_headless_turn,
)
from nexo.modes import DEFAULT_MODE, is_valid_mode
from nexo.redaction import redact_known_secrets
from nexo.terminal_theme import terminal_literal
from nexo.tool_observation_hints import HINT_EVENT, HINT_KINDS
from nexo.tool_web_specs import web_egress_notice
from nexo.workspace_diff import WorkspaceDiff, WorkspaceSnapshot

USAGE = (
    'Uso: nexo exec "<objetivo>" [--workspace DIR] [--mode MODO] [--effort NIVEL] '
    "[--permission ask|accept_edits|automatic] [--web off|docs|todo] [--timeout S] [--model OBJETIVO] "
    "[--conversation ID] [--data-root DIR] [--json]"
)
_DIFF_PREVIEW_CHARS = 4000


class _UsageError(ValueError):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="nexo exec", add_help=False)
    parser.add_argument("objective", nargs="*", help="Objetivo del turno ('-' lo lee de stdin).")
    parser.add_argument("--workspace", default="", help="Carpeta del proyecto (por defecto, la actual).")
    parser.add_argument("--mode", default=DEFAULT_MODE, choices=MODES)
    parser.add_argument("--effort", default=DEFAULT_EFFORT, choices=EFFORTS)
    parser.add_argument("--permission", default=DEFAULT_PERMISSION, choices=PERMISSIONS)
    parser.add_argument("--web", default=DEFAULT_NETWORK_ACCESS, choices=NETWORK_ACCESS_LEVELS, dest="network_access")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--model", default="auto", help="Objetivo de modelo, p.ej. ollama:qwen2.5:7b.")
    parser.add_argument("--conversation", default="", help="Conversacion existente sobre la que ejecutar el turno.")
    parser.add_argument(
        "--data-root", default="", help="Carpeta de datos de la conversacion (por defecto, la de Nexo)."
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser


def _help_text() -> str:
    return "\n".join(
        [
            USAGE,
            "",
            "Ejecuta UN turno sin interaccion y devuelve el resultado. Sin aprobaciones interactivas: lo que las",
            "requiere termina con codigo 2 y lo pendiente en el resultado.",
            "",
            "  --workspace DIR     Proyecto sobre el que trabaja (por defecto, la carpeta actual).",
            f"  --mode MODO         {', '.join(MODES)} (por defecto {DEFAULT_MODE}).",
            f"  --effort NIVEL      {', '.join(EFFORTS)} (por defecto {DEFAULT_EFFORT}).",
            f"  --permission P      {', '.join(PERMISSIONS)} (por defecto {DEFAULT_PERMISSION}). 'automatic' acepta",
            "                      la advertencia reforzada: usalo solo en carpetas de plena confianza.",
            f"  --web NIVEL         Red del turno: {', '.join(NETWORK_ACCESS_LEVELS)} (por defecto {DEFAULT_NETWORK_ACCESS}); como /web.",
            f"  --timeout S         Segundos maximos del turno (por defecto {int(DEFAULT_TIMEOUT_SECONDS)}).",
            "  --model OBJETIVO    Modelo a usar (por defecto, seleccion automatica).",
            "  --conversation ID   Ejecuta el turno en una conversacion existente via BridgeMultiplexer.",
            "  --data-root DIR     Donde guardar la conversacion del turno (por defecto, los datos de Nexo).",
            "  --json              Solo JSON nexo.exec/1 por stdout; el progreso va a stderr.",
            "",
            "Codigos de salida: 0 completado, 1 fallo, 2 requiere aprobacion, 3 error de uso o de entorno.",
        ]
    )


def _has_explicit_flag(argv: list[str], flag: str) -> bool:
    prefix = f"{flag}="
    for item in argv:
        if item == "--":
            break
        if item == flag or item.startswith(prefix):
            return True
    return False


def run_exec_cli(argv: list[str]) -> int:
    as_json = "--json" in argv
    if any(item in {"-h", "--help"} for item in argv):
        print(_help_text())
        return 0
    try:
        args = _build_parser().parse_args(argv)
        objective = " ".join(args.objective).strip()
        if objective == "-":
            objective = sys.stdin.read().strip()
        if not objective:
            raise _UsageError("falta el objetivo.")
        if args.conversation:
            from nexo.conversation_scope import validate_conversation_id

            try:
                args.conversation = validate_conversation_id(args.conversation)
            except ValueError as exc:
                raise _UsageError(str(exc)) from None
    except _UsageError as exc:
        return _usage_failure(f"Argumentos invalidos: {exc}", as_json)
    workspace = Path(args.workspace).expanduser() if args.workspace else Path(os.getcwd())
    if args.conversation:
        result = _run_conversation_turn(argv, args, objective)
    else:
        _print_web_egress_notice(args.network_access)
        result = run_headless_turn(
            workspace,
            objective,
            mode=args.mode,
            effort=args.effort,
            permission=args.permission,
            network_access=args.network_access,
            timeout=args.timeout,
            model_target=args.model,
            data_root=Path(args.data_root).expanduser() if args.data_root else None,
            on_progress=_print_progress,
        )
    if as_json:
        payload = result.to_dict()
        if notice := web_egress_notice(result.network_access):
            payload["egress_notice"] = {"channel": "web", "level": result.network_access, "message": notice}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(terminal_literal(render_summary(result)))
    return result.exit_code


def _run_conversation_turn(argv: list[str], args: argparse.Namespace, objective: str) -> HeadlessTurnResult:
    from nexo.cli_sessions import CliBridgeContext, CliOperationError, resolve_data_root
    from nexo.conversation_catalog import ConversationConflictError, ConversationNotFoundError
    from nexo.conversation_scope import PermissionMode

    conv_id = str(args.conversation)
    data_root = resolve_data_root(args.data_root or None)
    explicit_workspace = _has_explicit_flag(argv, "--workspace")
    explicit_mode = _has_explicit_flag(argv, "--mode")
    explicit_effort = _has_explicit_flag(argv, "--effort")
    explicit_permission = _has_explicit_flag(argv, "--permission")
    explicit_web = _has_explicit_flag(argv, "--web")
    explicit_model = _has_explicit_flag(argv, "--model")

    base: dict[str, Any] = {
        "conversation_id": conv_id,
        "workspace": str(Path(args.workspace).expanduser()) if explicit_workspace else "",
        "objective": redact_known_secrets(" ".join(objective.split()), 500),
        "mode": args.mode,
        "effort": args.effort,
        "permission": args.permission,
        "network_access": args.network_access,
    }
    if not is_valid_mode(args.mode) or not isinstance(args.timeout, (int, float)) or not 1 <= args.timeout <= 86_400:
        return HeadlessTurnResult(
            status="error",
            exit_code=EXIT_USAGE,
            reason="usage",
            error="Opciones de turno invalidas.",
            **base,
        )
    if explicit_workspace and not Path(args.workspace).expanduser().is_dir():
        return HeadlessTurnResult(
            status="error",
            exit_code=EXIT_USAGE,
            reason="usage",
            error=f"El workspace no existe o no es una carpeta: {args.workspace}",
            **base,
        )

    with CliBridgeContext(data_root, initial_conversation_id=conv_id) as ctx:
        try:
            summary = ctx.catalog.get(conv_id)
        except (ConversationNotFoundError, FileNotFoundError):
            return HeadlessTurnResult(
                status="error",
                exit_code=EXIT_USAGE,
                reason="not_found",
                error=f"Conversacion desconocida: {conv_id}",
                **base,
            )
        except ConversationConflictError as exc:
            return HeadlessTurnResult(
                status="error",
                exit_code=EXIT_USAGE,
                reason="conflict",
                error=str(exc),
                **base,
            )
        if summary.archived_at is not None:
            return HeadlessTurnResult(
                status="error",
                exit_code=EXIT_USAGE,
                reason="archived",
                error=f"La conversacion {conv_id} esta archivada; restaurala antes con 'nexo sessions restore {conv_id}'.",
                **base,
            )
        if ctx.is_foreign(conv_id):
            # nexo.exec/1 preserves exit 3 for lease_busy for existing consumers.
            return HeadlessTurnResult(
                status="error",
                exit_code=EXIT_USAGE,
                reason="lease_busy",
                error=f"La conversacion {conv_id} esta hospedada por otra superficie (lease activo); no se roba.",
                **base,
            )

        scope = ctx.scope_store.load(conv_id)
        if explicit_workspace:
            scope = scope.open_as_project(
                Path(args.workspace).expanduser().resolve(), data_root=ctx.scope_store.data_root
            )
        if explicit_permission:
            scope = scope.with_permission_mode(
                args.permission,
                warning_accepted=args.permission == PermissionMode.AUTOMATIC.value,
            )
        if explicit_effort:
            scope = scope.with_reasoning_effort(args.effort)
        if explicit_web:
            scope = scope.with_network_access(args.network_access)
        if explicit_model and args.model != "auto":
            scope = scope.with_model_target(args.model)
        _print_web_egress_notice(scope.network_access)
        if any((explicit_workspace, explicit_permission, explicit_effort, explicit_web, explicit_model)):
            ctx.scope_store.save(scope)

        base["workspace"] = str(scope.primary_working_directory or scope.scratch_directory)
        base["effort"] = scope.reasoning_effort.value
        base["permission"] = scope.permission_mode.value
        base["network_access"] = scope.network_access

        try:
            _, open_evs = ctx.request_until(
                "conversation.get",
                conversation_id=conv_id,
                done=lambda evs, _rid: any(
                    ev.get("type") == "conversation.scope" and ev.get("conversation_id") == conv_id for ev in evs
                ),
            )
        except CliOperationError as exc:
            return HeadlessTurnResult(
                status="error",
                exit_code=EXIT_USAGE,
                reason=exc.reason,
                error=str(exc),
                **base,
            )

        restored_approval = next((ev for ev in open_evs if ev.get("type") == "approval"), None)
        if restored_approval is not None:
            return HeadlessTurnResult(
                status="needs_approval",
                exit_code=EXIT_NEEDS_APPROVAL,
                reason=str(restored_approval.get("kind") or "approval"),
                pending=_pending_from_approval_event(restored_approval),
                **base,
            )

        assert ctx.multiplexer is not None
        session = next((item for item in ctx.multiplexer.open_sessions() if item.conversation_id == conv_id), None)
        if session is None:
            return HeadlessTurnResult(
                status="error",
                exit_code=EXIT_USAGE,
                reason="environment",
                error=f"No se pudo abrir la sesion de {conv_id}.",
                **base,
            )
        engine = session.engine
        base["egress_policy"] = _egress_policy_snapshot(engine, scope.network_access)
        if explicit_mode:
            engine.mode = args.mode
        base["mode"] = str(getattr(engine, "mode", args.mode) or args.mode)

        unavailable = _model_unavailable(engine)
        if unavailable:
            return HeadlessTurnResult(
                status="error",
                exit_code=EXIT_USAGE,
                reason="model_unavailable",
                error=unavailable,
                **base,
            )

        root = (scope.primary_working_directory or scope.scratch_directory).resolve()
        raw_ignored = getattr(getattr(engine, "project_context", None), "ignored_dirs", None) or ()
        ignored = {str(item) for item in raw_ignored}
        before = WorkspaceSnapshot.take(root, ignored) if ignored else WorkspaceSnapshot.take(root)

        meter = _Meter()
        tools: list[HeadlessToolCall] = []
        hints: dict[str, int] = dict.fromkeys(HINT_KINDS, 0)

        def on_evidence(event: Any) -> None:
            call = _tool_call(event)
            if call is not None and len(tools) < 200:
                tools.append(call)

        def on_hint(event: Any) -> None:
            for kind in (getattr(event, "payload", None) or {}).get("kinds", ()):
                if kind in hints:
                    hints[kind] += 1

        bus = getattr(engine, "event_bus", None)
        if bus is not None:
            bus.subscribe("tool_evidence_recorded", on_evidence)
            bus.subscribe(HINT_EVENT, on_hint)
        unmeter = _meter_model_calls(engine, meter)

        assert ctx.client is not None
        cursor = ctx.event_cursor()
        started = perf_counter()
        timed_out = False
        seen_phases = 0
        req_id = ctx.client.send("chat", conversation_id=conv_id, text=objective)
        try:

            def turn_finished(window: list[dict[str, Any]]) -> bool:
                nonlocal seen_phases
                for ev in window[seen_phases:]:
                    if ev.get("type") == "phase":
                        _print_progress(
                            ProgressUpdate(
                                stage=str(ev.get("stage") or ""),
                                message=str(ev.get("message") or ""),
                                iteration=int(ev.get("iteration") or 0),
                            )
                        )
                seen_phases = len(window)
                return any(
                    (ev.get("type") == "turn.end" and ev.get("conversation_id") == conv_id)
                    or (ev.get("type") == "busy" and ev.get("id") == req_id)
                    for ev in window
                )

            try:
                evs = ctx.wait_for(turn_finished, cursor=cursor, timeout=float(args.timeout))
            except TimeoutError:
                timed_out = True
                ctx.client.send("cancel", conversation_id=conv_id)
                try:
                    evs = ctx.wait_for(turn_finished, cursor=cursor, timeout=20.0)
                except TimeoutError:
                    evs = ctx.events_since(cursor)
        finally:
            if bus is not None:
                bus.unsubscribe("tool_evidence_recorded", on_evidence)
                bus.unsubscribe(HINT_EVENT, on_hint)
            unmeter()

        elapsed_ms = int((perf_counter() - started) * 1000)
        after = WorkspaceSnapshot.take(root, ignored) if ignored else WorkspaceSnapshot.take(root)
        changes = before.diff_to(after)
        return _result_from_bridge_events(
            engine,
            base,
            evs,
            req_id=req_id,
            timed_out=timed_out,
            tools=tuple(tools),
            changes=changes,
            meter=meter,
            elapsed_ms=elapsed_ms,
            hints=hints,
        )


def _pending_from_approval_event(event: dict[str, Any]) -> dict[str, object]:
    payload: dict[str, object] = {
        "kind": str(event.get("kind") or "approval"),
        "summary": str(event.get("summary") or ""),
        "confirm_strict": bool(event.get("confirm_strict")),
    }
    for key in ("turn_id", "job_id", "risk_level", "risk_class", "files"):
        if event.get(key):
            payload[key] = event[key]
    return payload


def _result_from_bridge_events(
    engine: Any,
    base: dict[str, Any],
    evs: list[dict[str, Any]],
    *,
    req_id: str,
    timed_out: bool,
    tools: tuple[HeadlessToolCall, ...],
    changes: WorkspaceDiff,
    meter: _Meter,
    elapsed_ms: int,
    hints: dict[str, int],
) -> HeadlessTurnResult:
    turn_end = next((ev for ev in reversed(evs) if ev.get("type") == "turn.end"), None)
    busy_ev = next((ev for ev in evs if ev.get("type") == "busy" and ev.get("id") == req_id), None)
    msg_ev = next((ev for ev in reversed(evs) if ev.get("type") == "message"), None)
    approval_ev = next((ev for ev in reversed(evs) if ev.get("type") == "approval"), None)
    error_ev = next((ev for ev in reversed(evs) if ev.get("type") == "error"), None)
    response = redact_known_secrets(str((msg_ev or {}).get("text") or ""), 40_000)
    pending = _pending_from_approval_event(approval_ev) if approval_ev is not None else None
    turn_status = str((turn_end or {}).get("status") or "")

    if timed_out:
        status, code, reason = "timeout", EXIT_FAILED, "timeout"
    elif busy_ev is not None:
        status, code, reason = "needs_approval", EXIT_NEEDS_APPROVAL, "awaiting_approval"
    elif turn_status == "awaiting_approval" or pending is not None:
        status, code, reason = "needs_approval", EXIT_NEEDS_APPROVAL, str((pending or {}).get("kind") or "approval")
    elif turn_status == "ok":
        status, code, reason = "completed", EXIT_COMPLETED, ""
    else:
        status, code, reason = "failed", EXIT_FAILED, turn_status or "error"

    last = getattr(getattr(engine, "model_caller", None), "last_call_result", None)
    return HeadlessTurnResult(
        status=status,
        exit_code=code,
        reason=reason,
        error=redact_known_secrets(str((error_ev or {}).get("message") or ""), 300) if status == "failed" else "",
        response=response,
        model=str(getattr(last, "model", "") or ""),
        tools=tools,
        changes=changes,
        validation=_validation(tools, {}),
        pending=pending,
        usage={
            "latency_ms": elapsed_ms,
            "tool_calls": len(tools),
            "iterations": meter.iterations,
            "model_calls": meter.calls,
            "prompt_tokens": meter.prompt_tokens if meter.calls else None,
            "output_tokens": meter.output_tokens if meter.calls else None,
        },
        hints=dict(hints),
        **base,
    )


def _usage_failure(message: str, as_json: bool) -> int:
    if as_json:
        payload = {"schema": SCHEMA, "status": "error", "exit_code": EXIT_USAGE, "reason": "usage", "error": message}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(terminal_literal(message), file=sys.stderr)
        print(USAGE, file=sys.stderr)
    return EXIT_USAGE


def _print_progress(update: ProgressUpdate) -> None:
    print(terminal_literal(f"[exec] {update.message}"), file=sys.stderr, flush=True)


def _print_web_egress_notice(level: str) -> None:
    if notice := web_egress_notice(level):
        print(terminal_literal(f"[exec] {notice}"), file=sys.stderr, flush=True)


def render_summary(result: HeadlessTurnResult) -> str:
    """Resumen legible (modo sin ``--json``)."""
    raw_latency = result.usage.get("latency_ms", 0)
    seconds = float(raw_latency if isinstance(raw_latency, (int, float)) else 0) / 1000
    head = f"nexo exec: {result.status} (codigo {result.exit_code})"
    if result.reason:
        head += f" - {result.reason}"
    details = [part for part in (result.model, f"{seconds:.1f} s" if seconds else "") if part]
    lines = [head + (" | " + " | ".join(details) if details else "")]
    if result.error:
        lines.append(f"Error: {result.error}")
    if result.response:
        lines += ["", result.response]
    if result.tools:
        lines += ["", f"Herramientas ({len(result.tools)}): " + ", ".join(tool.name for tool in result.tools[:12])]
    if result.changes.paths:
        listed = ", ".join(f"{path} ({kind})" for path, kind in _kinds(result)[:20])
        lines += ["", f"Cambios ({len(result.changes.changes)}): {listed}"]
        if result.changes.text:
            preview = result.changes.text[:_DIFF_PREVIEW_CHARS]
            lines += [
                "",
                preview
                + (
                    "\n[diff recortado; usa --json para el completo]" if len(result.changes.text) > len(preview) else ""
                ),
            ]
    tests = result.validation.get("tests_ran")
    if tests:
        lines += ["", "Pruebas: " + ("pasaron" if result.validation.get("tests_passed") else "fallaron")]
    if result.pending:
        lines += ["", f"Pendiente de aprobacion: {json.dumps(result.pending, ensure_ascii=False)}"]
    return "\n".join(lines)


def _kinds(result: HeadlessTurnResult) -> list[tuple[str, str]]:
    return [(change.path, change.kind) for change in result.changes.changes]
