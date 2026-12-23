"""``nexo missions``: catalogo, detalle, informe, reanudacion y cancelacion (F7).

Reutiliza ``CliBridgeContext`` (``BridgeMultiplexer`` y sus handlers ``mission.*``)
y exige confirmacion explicita para ``cancel``.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Mapping
from typing import Any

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
    confirm_destructive_action,
    emit_cli_error,
    emit_cli_output,
    normalize_subcommand_argv,
    resolve_data_root,
)

SCHEMA = "nexo.missions/1"
USAGE = (
    "Uso: nexo missions <list|show|report|resume|cancel> [mission_id] "
    "[--conversation ID] [--offset N] [--limit N] [--yes | --confirm TXT] [--data-root DIR] [--json]"
)
_ACTIONS = frozenset({"list", "show", "report", "resume", "cancel"})
_VALUE_FLAGS = frozenset({"--data-root", "--conversation", "--offset", "--limit", "--confirm"})
_RETIRED_FLAGS = {
    "--force": 'El flag --force fue retirado; usa --yes o --confirm "cancelar <mission_id>".',
    "-f": 'El flag -f fue retirado; usa --yes o --confirm "cancelar <mission_id>".',
}
_MISSION_ID_RE = re.compile(r"^mission_[0-9a-f]{12}$")


def _help_text() -> str:
    return "\n".join(
        [
            USAGE,
            "",
            "Consulta y controla misiones autonomas mediante BridgeMultiplexer.",
            "",
            "Subcomandos:",
            "  list [--offset N] [--limit N]       Lista el catalogo paginado de misiones.",
            "  show <mission_id>                   Muestra detalle y subagentes de la mision.",
            "  report <mission_id>                 Muestra el informe Markdown acotado.",
            "  resume <mission_id>                 Solicita reanudar la mision.",
            "  cancel <mission_id> [--yes]         Cancela la mision con confirmacion explicita.",
            "",
            "Opciones:",
            "  --conversation ID                   Conversacion duena de la mision (opcional).",
            "  --yes                               Confirma cancelacion sin terminal interactiva.",
            '  --confirm "cancelar <id>"           Token explicito de confirmacion para cancel.',
            "  --data-root DIR                     Carpeta de datos de Nexo.",
            "  --json                              Salida JSON versionada nexo.missions/1 (errores en stderr).",
            "  -h, --help                          Muestra esta ayuda.",
            "",
            "Codigos de salida: 0 completado, 1 fallo o no encontrada, 2 uso o falta confirmacion, 4 lease ocupado.",
        ]
    )


def _build_subcommand_parser(command: str) -> argparse.ArgumentParser:
    parser = CliArgumentParser(prog=f"nexo missions {command}", add_help=False)
    parser.add_argument("action")
    parser.add_argument("--data-root", default="")
    parser.add_argument("--json", action="store_true", dest="as_json")
    if command == "list":
        parser.add_argument("--offset", type=int, default=0)
        parser.add_argument("--limit", type=int, default=20)
    else:
        parser.add_argument("mission_id")
        parser.add_argument("--conversation", default="")
        if command == "cancel":
            group = parser.add_mutually_exclusive_group()
            group.add_argument("--yes", action="store_true")
            group.add_argument("--confirm", default=None)
    return parser


def _require_mission_id(raw: str) -> str:
    value = str(raw or "").strip()
    if not _MISSION_ID_RE.fullmatch(value):
        raise CliUsageError(
            f"Id de mision invalido: {value!r} (esperado mission_<12 hex>).",
            reason="usage",
        )
    return value


def _require_conversation_id(raw: str) -> str:
    from nexo.conversation_scope import validate_conversation_id

    try:
        return validate_conversation_id(raw)
    except ValueError as exc:
        raise CliUsageError(str(exc), reason="usage") from None


def _pick_unleased_conversation(ctx: CliBridgeContext) -> str | None:
    for row in ctx.catalog.list(include_archived=False):
        if not ctx.is_foreign(row.conversation_id):
            return row.conversation_id
    return None


def _fetch_catalog_page(ctx: CliBridgeContext, *, offset: int, limit: int) -> dict[str, Any]:
    active_rows = ctx.catalog.list(include_archived=False)
    if not active_rows:
        return {"missions": [], "next_offset": None, "truncated": False}
    host_cid = _pick_unleased_conversation(ctx)
    if host_cid is None or ctx.client is None:
        from types import SimpleNamespace

        from nexo.bridge.mission_catalog import mission_catalog

        return mission_catalog(
            SimpleNamespace(conversation_scope_store=ctx.scope_store, agent_runtime=None),
            (),
            offset=offset,
            limit=limit,
        )
    _, evs = ctx.request_until(
        "mission.list",
        conversation_id=host_cid,
        offset=offset,
        limit=limit,
        done=lambda window, rid: any(ev.get("type") == "mission.catalog" and ev.get("id") == rid for ev in window),
    )
    catalog_ev = next(ev for ev in evs if ev.get("type") == "mission.catalog")
    return dict(catalog_ev.get("catalog") or {})


def _locate_mission(
    ctx: CliBridgeContext,
    mission_id: str,
    explicit_cid: str | None,
) -> tuple[str, dict[str, Any] | None]:
    offset = 0
    matched: dict[str, Any] | None = None
    while True:
        page = _fetch_catalog_page(ctx, offset=offset, limit=50)
        for row in page.get("missions", ()):
            if row.get("mission_id") == mission_id and (
                explicit_cid is None or row.get("conversation_id") == explicit_cid
            ):
                matched = dict(row)
                break
        if matched is not None or page.get("next_offset") is None:
            break
        offset = int(page["next_offset"])
    if matched is None:
        if explicit_cid is not None:
            return explicit_cid, None
        raise CliOperationError(
            f"Mision no encontrada: {mission_id}",
            exit_code=EXIT_FAILED,
            reason="not_found",
            extra={"mission_id": mission_id},
        )
    if matched.get("archived"):
        raise CliOperationError(
            f"La mision {mission_id} pertenece a una conversacion archivada ({matched.get('conversation_id')}).",
            exit_code=EXIT_FAILED,
            reason="archived",
            extra={"mission_id": mission_id, "conversation_id": matched.get("conversation_id")},
        )
    return str(matched["conversation_id"]), matched


def _delegation_receipts(
    ctx: CliBridgeContext,
    owner_cid: str,
    mission_id: str,
    extras: object,
) -> list[dict[str, Any]]:
    from pathlib import Path

    from nexo.mission_verification import MissionVerifier
    from nexo.runtime.storage import JobStore
    from nexo.subagent_acceptance import redact_surface_value

    if not isinstance(extras, Mapping) or extras.get("kind") != "subagents" or extras.get("available") is not True:
        return []
    job_id = extras.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        return []
    # The successfully correlated bridge response authorizes exactly this job
    # in the same conversation runtime. Never search another workspace's jobs.
    try:
        scope = ctx.scope_store.load(owner_cid)
        conversation_dir = ctx.scope_store.conversation_dir(owner_cid)
        runtime_dir = conversation_dir.resolve() / "runtime"
        jobs_dir = runtime_dir / "jobs"
        if jobs_dir.resolve() != jobs_dir or not jobs_dir.is_dir():
            return []
        store = JobStore(jobs_dir)
        job = store.get(job_id)
    except (FileNotFoundError, KeyError, ValueError, OSError):
        return []
    if job.artifacts.get("mission_id") != mission_id:
        return []
    raw_root = getattr(scope, "primary_working_directory", None)
    project_root = Path(raw_root).resolve() if raw_root else None
    receipts = MissionVerifier().read_delegation_receipts(store, job, project_root=project_root)
    return list(redact_surface_value(receipts))


def _render_missions_text(command: str, payload: Mapping[str, Any]) -> str:
    if command == "list":
        rows = payload.get("missions", [])
        if not rows:
            return "Sin misiones registradas."
        lines = [f"Misiones ({len(rows)}):"]
        for row in rows:
            hosted = " [hospedada en otra superficie]" if row.get("hosted_elsewhere") else ""
            lines.append(
                f"- {row['mission_id']} [{row.get('status', '')}] ({row.get('conversation_id', '')}) "
                f"{row.get('goal', '')}{hosted}"
            )
        return "\n".join(lines)
    if command == "show":
        mission = payload["mission"]
        lines = [
            f"Mision: {mission.get('mission_id', '')}",
            f"Conversacion: {payload.get('conversation_id', '')}",
            f"Objetivo: {mission.get('goal', '')}",
            f"Estado: {mission.get('status', '')}" + (f" (fase {mission['phase']})" if mission.get("phase") else ""),
        ]
        if mission.get("summary"):
            lines.append(f"Resumen: {mission['summary']}")
        for record in payload.get("delegation_receipts", []):
            for task in record["tasks"]:
                covered = len(task.get("covered_requirement_ids", []) or ())
                missing = len(task.get("missing_requirement_ids", []) or ())
                legacy_tag = " [legacy]" if task.get("legacy") else ""
                lines.append(
                    f"Subagente {task['role']} ({task['task_id']}): "
                    f"estado={task.get('status', '')} entrega={task['delivery_state']} "
                    f"veredicto={task['parent_verdict']} acreditado={bool(task.get('accredited', False))} "
                    f"requisitos={covered}/{covered + missing}{legacy_tag}"
                )
        return "\n".join(lines)
    if command == "report":
        return str(payload.get("report", {}).get("content") or "")
    return (
        f"Mision {payload.get('mission_id', '')} ({command}): "
        f"estado={payload.get('mission_status', '')} job={payload.get('job_id', '')}"
    )


def run_missions_cli(argv: list[str]) -> int:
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
        payload = _execute_missions_command(command, args, data_root)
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

    emit_cli_output(payload, as_json=as_json, text=_render_missions_text(command, payload))
    return EXIT_OK


def _execute_missions_command(command: str, args: argparse.Namespace, data_root: Any) -> dict[str, Any]:
    with CliBridgeContext(data_root) as ctx:
        if command == "list":
            if not 0 <= int(args.offset) <= 10_000:
                raise CliUsageError("offset debe estar entre 0 y 10000.", reason="usage")
            if not 1 <= int(args.limit) <= 50:
                raise CliUsageError("limit debe estar entre 1 y 50.", reason="usage")
            page = _fetch_catalog_page(ctx, offset=int(args.offset), limit=int(args.limit))
            rows = [
                {**row, "hosted_elsewhere": ctx.is_foreign(str(row.get("conversation_id", "")))}
                for row in page.get("missions", ())
            ]
            return build_envelope(
                SCHEMA,
                "list",
                ok=True,
                exit_code=EXIT_OK,
                count=len(rows),
                missions=rows,
                next_offset=page.get("next_offset"),
                truncated=bool(page.get("truncated")),
            )

        mission_id = _require_mission_id(args.mission_id)
        explicit_cid = _require_conversation_id(args.conversation) if args.conversation else None
        owner_cid, catalog_row = _locate_mission(ctx, mission_id, explicit_cid)
        if ctx.is_foreign(owner_cid):
            raise CliOperationError(
                f"La conversacion {owner_cid} esta hospedada por otra superficie (lease activo); no se roba.",
                exit_code=EXIT_LEASE_BUSY,
                reason="lease_busy",
                extra={"mission_id": mission_id, "conversation_id": owner_cid, "hosted_elsewhere": True},
            )

        assert ctx.client is not None
        if command == "show":
            _, snap_evs = ctx.request_until(
                "mission.get",
                conversation_id=owner_cid,
                done=lambda evs, rid: any(ev.get("type") == "mission.snapshot" and ev.get("id") == rid for ev in evs),
            )
            snap_ev = next(ev for ev in snap_evs if ev.get("type") == "mission.snapshot")
            mission_payload = snap_ev.get("mission")
            if not isinstance(mission_payload, Mapping) or mission_payload.get("mission_id") != mission_id:
                mission_payload = dict(catalog_row or {"mission_id": mission_id})
            else:
                mission_payload = dict(mission_payload)

            _, sub_evs = ctx.request_until(
                "mission.subagents.get",
                conversation_id=owner_cid,
                mission_id=mission_id,
                done=lambda evs, rid: any(
                    ev.get("type") == "mission.extras.snapshot" and ev.get("id") == rid for ev in evs
                ),
            )
            sub_ev = next(ev for ev in sub_evs if ev.get("type") == "mission.extras.snapshot")
            extras = sub_ev.get("extras")
            receipts = _delegation_receipts(ctx, owner_cid, mission_id, extras)
            extra_fields: dict[str, Any] = {"delegation_receipts": receipts} if receipts else {}
            return build_envelope(
                SCHEMA,
                "show",
                ok=True,
                exit_code=EXIT_OK,
                conversation_id=owner_cid,
                mission=mission_payload,
                subagents=extras,
                **extra_fields,
            )

        if command == "report":
            _, rep_evs = ctx.request_until(
                "mission.report.get",
                conversation_id=owner_cid,
                mission_id=mission_id,
                done=lambda evs, rid: any(ev.get("type") == "mission.report" and ev.get("id") == rid for ev in evs),
            )
            rep_ev = next(ev for ev in rep_evs if ev.get("type") == "mission.report")
            return build_envelope(
                SCHEMA,
                "report",
                ok=True,
                exit_code=EXIT_OK,
                mission_id=mission_id,
                conversation_id=owner_cid,
                report=dict(rep_ev.get("report") or {}),
            )

        if command == "resume":
            _, res_evs = ctx.request_until(
                "mission.resume",
                conversation_id=owner_cid,
                mission_id=mission_id,
                done=lambda evs, rid: any(
                    ev.get("type") == "mission.resume.result" and ev.get("id") == rid for ev in evs
                ),
            )
            res_ev = next(ev for ev in res_evs if ev.get("type") == "mission.resume.result")
            return build_envelope(
                SCHEMA,
                "resume",
                ok=True,
                exit_code=EXIT_OK,
                mission_id=mission_id,
                conversation_id=owner_cid,
                job_id=str(res_ev.get("job_id") or ""),
                mission_status=str(res_ev.get("status") or ""),
            )

        # command == "cancel"
        token = f"cancelar {mission_id}"
        confirm_destructive_action(
            warning_text=f"ATENCION: se cancelara la mision {mission_id} (los cambios ya aplicados se conservan).",
            expected_token=token,
            yes_flag=bool(args.yes),
            confirm_value=args.confirm,
            without_tty_hint=(
                f"Se requiere confirmacion para cancelar {mission_id}. Sin terminal interactiva, "
                f'pasa --yes o --confirm "{token}".'
            ),
            show_prompt=not bool(args.as_json),
        )
        _, can_evs = ctx.request_until(
            "mission.cancel",
            conversation_id=owner_cid,
            mission_id=mission_id,
            done=lambda evs, rid: any(ev.get("type") == "mission.cancel.result" and ev.get("id") == rid for ev in evs),
        )
        can_ev = next(ev for ev in can_evs if ev.get("type") == "mission.cancel.result")
        return build_envelope(
            SCHEMA,
            "cancel",
            ok=True,
            exit_code=EXIT_OK,
            mission_id=mission_id,
            conversation_id=owner_cid,
            job_id=str(can_ev.get("job_id") or ""),
            mission_status=str(can_ev.get("status") or ""),
        )
