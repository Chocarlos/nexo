"""Wiring REAL de subagents al runtime (GAP-NEXO-009).

`nexo/subagents.py` construye el contrato, el enforcement (tool-scope, output
contract, workspace-scope, redaccion) y el merge con un ejecutor INYECTABLE. Lo que
faltaba para que NO fuera codigo muerto: (1) un ejecutor REAL dirigido por el
`model_caller` del runtime (no un fake), y (2) una orquestacion alcanzable que
corra el scheduler y mergee resultados en los artifacts del padre.

Diseno (per non-negotiables): aislado del reactive loop (no toca la logica de
decision del JobExecutor); cualquier `proposed_patch` queda STAGED bajo
`subagent_proposed_patches` para el approval EXISTENTE del padre — nunca se
auto-aplica. Threading, no asyncio (via SubAgentScheduler).
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from nexo.agent_profiles import AgentProfileRegistry
from nexo.cancellation import current_cancel_event, raise_if_cancelled
from nexo.contracts import JsonDict
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.execution_isolation import ExecutionIsolation, known_isolation
from nexo.filesystem_scope import MutationPathChangedError, assert_lexical_chain_clean
from nexo.jobs import new_job_id
from nexo.llm_json import call_json_model_with_retries, estimate_tokens, estimate_tokens_for_messages
from nexo.redaction import redact_sensitive_text
from nexo.runtime.budget_ledger import BudgetLedgerError
from nexo.structured_outputs import StructuredOutputParser
from nexo.subagent_acceptance import (
    AUTHORIZED_TEST_EXECUTORS,
    RESERVED_CHILD_AUTHORITY_FIELDS,
    build_test_evidence_record,
    compute_files_digest,
    patch_digest,
)
from nexo.subagents import (
    InvalidSubagentOutputError,
    SubAgentExecutor,
    SubAgentResult,
    SubAgentRunner,
    SubAgentTask,
    _patch_paths,
    _path_escapes_scope,
    build_subagent_delta,
    merge_into_parent,
)
from nexo.tool_read_window import render_numbered_lines
from nexo.tool_registry_views import EXPLORER_ALLOWED_TOOLS, ScopedToolRegistryView
from nexo.turn_observations import observation_scope, retain_observation
from nexo.turn_tool_loop import _sanitize_tool_arguments, tool_has_side_effects

SubagentUsageObserver = Callable[[SubAgentTask, int, str, object, int], None]

_OUTPUT_INSTRUCTION = (
    "Responde SOLO con un objeto JSON con las claves: summary (str), findings (lista de str), "
    "artifact_refs (lista de str), tools_used (lista de str). Si y solo si tu rol permite "
    "proponer cambios, incluye proposed_patch: {changes: [...]} donde cada cambio es "
    "{path, edits: [{search, replace}]} para modificar un archivo existente sin reescribirlo "
    "(search = lineas existentes copiadas literalmente, con 1-2 lineas de contexto que lo hagan unico) "
    "o {path, content} con el archivo completo si es nuevo o el cambio es masivo. No incluyas nada mas."
)

# Materializa los `edits` de un proposed_patch a `content` completo: (patch) -> (patch, errores).
PatchMaterializer = Callable[[dict], tuple[dict, tuple[str, ...]]]
# Lee el texto de un archivo del workspace para la ronda de reparacion: (path) -> texto | None.
FileReader = Callable[[str], "str | None"]

# Presupuestos del mini-loop de tools del subagente (Ola C2): ademas del budget
# de tokens existente, un presupuesto duro de llamadas a tools.
_SUBAGENT_MAX_TOOL_ITERATIONS = 6
_SUBAGENT_MAX_TOOL_CALLS = 12
_SUBAGENT_OBSERVATION_MAX_CHARS = 6_000
# Presupuesto COLECTIVO de evidencia para el paso final: se reparte de forma
# equitativa entre las observaciones tool (con piso por observacion) para que
# el informe JSON razone sobre la evidencia completa sin disparar el prompt.
_SUBAGENT_EVIDENCE_BUDGET_CHARS = 16_000
_SUBAGENT_OBSERVATION_MIN_CHARS = 1_500
# Lectura maxima del archivo en la ronda de reparacion de patches.
_REPAIR_FILE_MAX_CHARS = 512_000


def _validate_subagent_report(payload: object) -> None:
    if not isinstance(payload, dict):
        raise ValueError("El informe del subagente debe ser un objeto JSON.")
    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("summary debe ser un texto no vacio.")
    for field in ("findings", "artifact_refs", "tools_used", "limits"):
        items = payload.get(field, [])
        if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
            raise ValueError(f"{field} debe ser una lista de texto.")

    delivery_state = payload.get("delivery_state", "not_delivered")
    if delivery_state not in ("delivered", "not_delivered"):
        raise ValueError("delivery_state debe ser delivered o not_delivered.")
    patch = payload.get("proposed_patch")
    if patch is not None:
        _validate_proposed_patch(patch)


def _validate_proposed_patch(patch: object) -> None:
    if not isinstance(patch, dict) or not _patch_paths(patch):
        raise ValueError("proposed_patch debe ser un objeto con al menos una ruta.")
    changes = patch.get("changes", [])
    if not isinstance(changes, list) or not isinstance(patch.get("files", []), list):
        raise ValueError("changes y files del proposed_patch deben ser listas.")
    parser = StructuredOutputParser()
    for change in changes:
        if not isinstance(change, dict) or not _patch_paths(change):
            raise ValueError("Cada cambio del proposed_patch debe ser un objeto con ruta.")
        if "content" in change and not isinstance(change["content"], str):
            raise ValueError("content debe ser texto.")
        edits_error = parser.parse_file_change(change).edits_error
        if edits_error:
            raise ValueError(edits_error)


def _has_edits(patch: dict) -> bool:
    changes = patch.get("changes")
    return isinstance(changes, list) and any(isinstance(c, dict) and c.get("edits") is not None for c in changes)


def _materialize_edits(task: SubAgentTask, payload: dict, materializer: PatchMaterializer | None) -> dict:
    """Convierte `edits` a contenido completo ANTES de que el runner valide scope y contrato.

    Solo materializa cuando el rol puede proponer patches y todas las rutas estan dentro de su
    workspace_scope (asi un subagente no lee archivos ajenos a traves del mensaje de error). Si no,
    el payload pasa intacto y `SubAgentRunner.run` lo bloquea. Un patch con `edits` que no se pueda
    materializar se descarta (nunca se stagea): sin `content` equivaldria a vaciar el archivo.
    """
    patch = payload.get("proposed_patch")
    if not isinstance(patch, dict) or not _has_edits(patch):
        return payload
    if task.output_contract != "patch" or any(
        _path_escapes_scope(p, task.workspace_scope) for p in _patch_paths(patch)
    ):
        return payload
    errors: tuple[str, ...]
    if materializer is None:
        materialized, errors = patch, ("no hay patcher disponible para materializar los edits",)
    else:
        try:
            materialized, errors = materializer(patch)
        except Exception as exc:  # noqa: BLE001 - un fallo del materializador no rompe al subagente
            materialized, errors = patch, (f"fallo al materializar los edits: {exc.__class__.__name__}",)
    if not errors:
        return {**payload, "proposed_patch": materialized}
    findings = list(payload.get("findings") or []) if isinstance(payload.get("findings"), list) else []
    findings.extend(f"proposed_patch descartado: {error}" for error in errors)
    return {**{k: v for k, v in payload.items() if k != "proposed_patch"}, "findings": findings}


def _provider_has_tool_transport(model_caller, model_alias: str) -> bool:
    try:
        with model_caller._registry_lock:  # noqa: SLF001 - mismo patron que el seam del turno
            provider = model_caller.providers.get(model_alias)
    except AttributeError:
        return False
    return provider is not None


def _tool_definitions_for(registry, allowed_tools: tuple) -> tuple:
    """ToolDefinitions del registry limitadas al allowlist del task."""

    from nexo.tool_schemas import tool_spec_to_definition

    definitions = []
    for spec in registry.specs:
        if spec.name not in set(allowed_tools):
            continue
        definition = tool_spec_to_definition(spec)
        if definition is not None:
            definitions.append(definition)
    definitions.sort(key=lambda item: item.name)
    return tuple(definitions)


def _rebalance_tool_observations(messages: list, tool_message_indexes: list[int]) -> list:
    """Reparte el presupuesto colectivo de evidencia entre las observaciones."""
    count = len(tool_message_indexes)
    if count == 0:
        return messages
    per_tool = min(
        _SUBAGENT_OBSERVATION_MAX_CHARS,
        max(_SUBAGENT_OBSERVATION_MIN_CHARS, _SUBAGENT_EVIDENCE_BUDGET_CHARS // count),
    )
    if per_tool >= _SUBAGENT_OBSERVATION_MAX_CHARS:
        return messages
    from nexo.llm_providers.base import ModelMessage, ToolResultContent

    rebalanced = list(messages)
    for index in tool_message_indexes:
        message = rebalanced[index]
        part = message.content[0] if isinstance(message.content, tuple) else None
        if not isinstance(part, ToolResultContent) or len(part.content) <= per_tool:
            continue
        rebalanced[index] = ModelMessage(
            role="tool",
            content=(
                ToolResultContent(
                    tool_call_id=part.tool_call_id,
                    content=part.content[:per_tool] + "\n[... recortado para presupuesto de evidencia]",
                    is_error=part.is_error,
                ),
            ),
        )
    return rebalanced


def _record_subagent_test_result(
    test_evidence_sink: list[JsonDict] | None,
    *,
    task_role: str,
    call_name: str,
    sanitized: dict,
    tool_result,
    base_revision: int | None,
    project_root: Path | None,
    target_paths: tuple[str, ...],
) -> None:
    if test_evidence_sink is None or task_role not in AUTHORIZED_TEST_EXECUTORS:
        return
    if call_name not in {"run_tests", "run_relevant_tests", "run_full_test_suite"}:
        return
    artifacts_dict = dict(getattr(tool_result, "artifacts", None) or {})
    if artifacts_dict.get("skipped"):
        return
    raw_rc = artifacts_dict.get("returncode")
    outcome_str = str(artifacts_dict.get("outcome") or "").strip().lower()
    passed = (
        getattr(tool_result, "status", "") == "ok"
        and (raw_rc == 0 or (raw_rc is None and outcome_str in {"", "pass"}))
        and outcome_str in {"", "pass"}
    )
    cmd = str(artifacts_dict.get("command") or sanitized.get("command") or call_name).strip()
    out_text = str(getattr(tool_result, "output", "") or "").strip()
    if not cmd or not out_text:
        return
    rev = base_revision if type(base_revision) is int and base_revision >= 0 else 0
    files_digest = compute_files_digest(project_root, target_paths)
    evidence_id = str(artifacts_dict.get("tool_evidence_id") or "")
    test_evidence_sink.append(
        build_test_evidence_record(
            executor_role=task_role,
            command=cmd,
            output=out_text,
            passed=passed,
            base_revision=rev,
            validation_revision=rev,
            tested_patch_digest="",
            target_paths=target_paths,
            files_digest=files_digest,
            base_files_digest=files_digest,
            fence_valid=True,
            evidence_id=evidence_id,
            ledger_evidence_id=evidence_id,
        )
    )


_STAGING_SKIP_DIRS = frozenset(
    {
        ".git",
        ".chatbot_data",
        ".nexo",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".test_tmp",
    }
)


def _copy_clean_tree_to_staging(source_root: Path, staging_root: Path) -> None:
    root = Path(source_root).resolve()
    staging_root.mkdir(parents=True, exist_ok=True)
    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        cur_path = Path(current)
        if is_link_or_reparse_point(cur_path):
            raise ValueError("El workspace contiene un enlace o punto de reanalisis no permitido.")
        kept_dirs: list[str] = []
        for dname in dirnames:
            if dname in _STAGING_SKIP_DIRS:
                continue
            cand = cur_path / dname
            if is_link_or_reparse_point(cand):
                raise ValueError(f"El workspace contiene un enlace o punto de reanalisis: {dname}")
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs
        rel_dir = cur_path.relative_to(root)
        dst_dir = staging_root / rel_dir
        dst_dir.mkdir(parents=True, exist_ok=True)
        for fname in filenames:
            src_file = cur_path / fname
            if is_link_or_reparse_point(src_file):
                raise ValueError(f"Archivo enlazado no permitido al preparar staging: {fname}")
            shutil.copy2(src_file, dst_dir / fname)


def _fence_is_valid(workspace_locks: object | None, *, job_id: str, paths: tuple[str, ...]) -> bool:
    if workspace_locks is None or not paths:
        return True
    conflicting_fn = getattr(workspace_locks, "conflicting_write_locks", None)
    if callable(conflicting_fn):
        try:
            if conflicting_fn(paths, exclude_job_id=job_id):
                return False
        except Exception:
            return False
    validate_fn = getattr(workspace_locks, "validate_write_access", None)
    list_fn = getattr(workspace_locks, "list_locks", None)
    if callable(validate_fn) and callable(list_fn):
        try:
            locks = list_fn()
            held_write = (
                tuple(
                    lock
                    for lock in locks
                    if getattr(lock, "owner_job_id", "") == job_id
                    and getattr(lock, "mode", "") == "write"
                    and getattr(lock, "state", "") == "locked_write"
                    and not getattr(lock, "is_expired", False)
                )
                if isinstance(locks, Iterable)
                else ()
            )
            if held_write:
                result = validate_fn(job_id, targets=paths, lock_result=held_write)
                if not bool(getattr(result, "ok", result)):
                    return False
        except Exception:
            return False
    return True


def run_staged_patch_verification(
    *,
    base_root: Path,
    proposed_patch: dict,
    command: str = "",
    shell_runner: object | None = None,
    workspace_locks: object | None = None,
    job_id: str = "",
    task_role: str = "parent",
    target_paths: tuple[str, ...] = (),
    base_revision: int = 0,
) -> dict[str, object]:
    """Verify a pending subagent patch inside an isolated staging copy without mutating base_root."""
    from nexo.patcher import PendingPatch, RepoPatcher
    from nexo.project_context import ProjectContextManager
    from nexo.shell_runner import SafeShellRunner

    if task_role not in AUTHORIZED_TEST_EXECUTORS:
        raise PermissionError(f"Rol sin autoridad para ejecutar pruebas: {task_role or 'desconocido'}.")
    root = Path(base_root).resolve()
    pending_patch = PendingPatch.from_dict(proposed_patch)
    if pending_patch is None:
        raise ValueError("El patch propuesto no contiene cambios validos para staging.")
    scoped_paths = tuple(dict.fromkeys([*pending_patch.paths, *(str(p).replace("\\", "/") for p in target_paths if p)]))
    base_files_digest = compute_files_digest(root, scoped_paths)
    fence_ok = _fence_is_valid(workspace_locks, job_id=job_id, paths=scoped_paths)
    tested_patch_digest = patch_digest(proposed_patch)

    if not fence_ok:
        return {
            "command": command.strip() or "pytest -q",
            "output": "Fence de workspace invalido antes de iniciar la prueba en staging.",
            "passed": False,
            "returncode": 1,
            "patch_digest": tested_patch_digest,
            "files_digest": "",
            "base_files_digest": base_files_digest,
            "target_paths": scoped_paths,
            "fence_valid": False,
            "base_revision": base_revision,
        }

    with TemporaryDirectory(prefix="nexo-subagent-stage-") as td:
        td_path = Path(td)
        staging_root = td_path / "workspace"
        _copy_clean_tree_to_staging(root, staging_root)
        staging_ctx = ProjectContextManager(
            staging_root,
            ".chatbot_data",
            data_dir_override=td_path / "meta",
            discover_project_root=False,
        )
        staging_patcher = RepoPatcher(staging_ctx)
        staging_patcher.apply(pending_patch)
        tested_files_digest = compute_files_digest(staging_root, scoped_paths)

        timeout_sec = int(getattr(shell_runner, "timeout_seconds", 60) or 60)
        isolation_fn = getattr(shell_runner, "isolation_if_known", None)
        raw_iso = isolation_fn() if callable(isolation_fn) else known_isolation(shell_runner)
        isolation = raw_iso if isinstance(raw_iso, ExecutionIsolation) else None
        risk_profile = str(getattr(getattr(shell_runner, "risk_policy", None), "risk_profile", "") or "")
        staged_runner = SafeShellRunner(
            staging_root,
            timeout_seconds=timeout_sec,
            isolation=isolation,
            risk_profile=risk_profile,
        )
        raw_cmd = str(command or "").strip()
        if (
            raw_cmd
            and "[ruta local]" not in raw_cmd
            and raw_cmd not in {"run_tests", "run_relevant_tests", "run_full_test_suite"}
        ):
            pending_action = staged_runner.prepare_test_command(raw_cmd)
        else:
            pending_action = staged_runner.prepare_internal_test_action()

        if pending_action is None:
            return {
                "command": raw_cmd or "run_tests",
                "output": "No se detecto suite de pruebas ejecutable en staging.",
                "passed": False,
                "returncode": 1,
                "patch_digest": tested_patch_digest,
                "files_digest": tested_files_digest,
                "base_files_digest": base_files_digest,
                "target_paths": scoped_paths,
                "fence_valid": False,
                "base_revision": base_revision,
            }
        if pending_action.requires_confirmation:
            return {
                "command": raw_cmd or pending_action.command_text,
                "output": "El comando de pruebas en staging requiere aprobacion explicita y no se autoaprueba.",
                "passed": False,
                "returncode": 1,
                "patch_digest": tested_patch_digest,
                "files_digest": tested_files_digest,
                "base_files_digest": base_files_digest,
                "target_paths": scoped_paths,
                "fence_valid": False,
                "base_revision": base_revision,
            }
        exec_res = staged_runner.execute(pending_action)
        rendered_cmd = pending_action.command_text
        rendered_out = exec_res.render(900)
        base_unchanged = compute_files_digest(root, scoped_paths) == base_files_digest
        staged_unchanged = compute_files_digest(staging_root, scoped_paths) == tested_files_digest
        fence_still_ok = _fence_is_valid(workspace_locks, job_id=job_id, paths=scoped_paths)
        fence_valid = base_unchanged and staged_unchanged and fence_still_ok
        passed = exec_res.returncode == 0 and fence_valid
        if not fence_valid:
            rendered_out = f"{rendered_out}\n[fence invalido: contenido o bloqueo cambio durante la prueba]".strip()
        return {
            "command": rendered_cmd,
            "output": rendered_out,
            "passed": passed,
            "returncode": exec_res.returncode,
            "patch_digest": tested_patch_digest,
            "files_digest": tested_files_digest,
            "base_files_digest": base_files_digest,
            "target_paths": scoped_paths,
            "fence_valid": fence_valid,
            "base_revision": base_revision,
        }


@observation_scope()
def _run_tool_mini_loop(
    model_caller,
    *,
    model_alias: str,
    registry,
    tools: tuple,
    system: str,
    user: str,
    max_tool_iterations: int,
    max_tool_calls: int,
    parent_job_id: str = "",
    task_role: str = "",
    base_revision: int | None = None,
    project_root: Path | None = None,
    target_paths: tuple[str, ...] = (),
    test_evidence_sink: list[JsonDict] | None = None,
    budget=None,
    token_counter: list[int] | None = None,
) -> tuple[str, list[str], int, list[str], list]:
    """Fase de recoleccion: pensamiento -> tool_call -> observacion.

    El subagente sigue siendo fuente EXTERNA no confiable: side-effects pasan
    por el backstop fail-closed de ``AgentToolRegistry.execute`` (source
    ``subagent``) y las herramientas bloqueadas por aprobacion NO se elevan:
    quedan anotadas en el transcript y como finding de evidencia. Devuelve
    (transcript_de_tools, nombres_ejecutados, llamadas_realizadas,
    notas_de_bloqueo, messages_completos): la conversacion completa — eco del
    assistant + observaciones redactadas rebalanceadas al presupuesto
    colectivo — alimenta el paso final JSON (continuidad de evidencia, fin del
    embudo de 400 chars); el transcript plano queda solo para log/artifacts.
    """

    from dataclasses import replace

    from nexo.llm_providers.base import ModelMessage, ToolResultContent

    def result_message(call, text: str, *, is_error: bool):
        return ModelMessage(
            role="tool",
            content=(ToolResultContent(tool_call_id=call.id, content=text, is_error=is_error),),
        )

    messages: list = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": user + "\n\nPuedes usar las tools expuestas para reunir evidencia antes de responder.",
        },
    ]
    executed: list[str] = []
    blocked_notes: list[str] = []
    calls_used = 0
    lines: list[str] = []
    tool_message_indexes: list[int] = []
    exposed_names = {tool.name for tool in tools}
    seen_reads: set[tuple[str, str]] = set()
    for iteration in range(max(1, max_tool_iterations)):
        raise_if_cancelled()
        if budget is not None and budget.execution_cutoff():
            lines.append("[presupuesto compartido agotado]")
            blocked_notes.append("[presupuesto] Presupuesto compartido de turno agotado.")
            break
        if calls_used >= max_tool_calls:
            lines.append("[presupuesto de tools agotado]")
            break
        try:
            result = model_caller.call_model(list(messages), model_alias, tools=tools)
        except BudgetLedgerError:
            raise
        except Exception:  # noqa: BLE001 - una fase de tools rota no tumba al subagente
            lines.append("[fase de tools no disponible]")
            break
        if token_counter is not None:
            pt = getattr(result, "prompt_tokens", 0) or 0
            ot = getattr(result, "output_tokens", 0) or 0
            if isinstance(pt, int) and isinstance(ot, int):
                token_counter[0] += max(0, pt) + max(0, ot)
        if not result.tool_calls:
            if result.response.strip():
                # Respuesta textual sin tools: se conserva en el hilo (redactada)
                # para que el paso final no arranque de cero.
                messages.append(
                    ModelMessage(role="assistant", content=redact_sensitive_text(result.response.strip(), 2000))
                )
                lines.append(f"[modelo] {result.response.strip()[:500]}")
            break
        # Cada observacion necesita su antecedente: el assistant con sus llamadas (id propio si el proveedor no lo
        # dio) y una observacion por cada una, tambien las rechazadas; un historial desparejado lo rechazan los
        # proveedores y desorienta al modelo, que repetia llamadas sin ver sus resultados.
        calls = tuple(
            replace(call, id=call.id or f"sub_{iteration}_{index}")
            for index, call in enumerate(tuple(result.tool_calls)[:8])
        )
        messages.append(ModelMessage(role="assistant", content=result.response or "", tool_calls=calls))
        for call in calls:
            if calls_used >= max_tool_calls:
                lines.append("[presupuesto de tools agotado]")
                messages.append(result_message(call, "Presupuesto de tools agotado.", is_error=True))
                continue
            if call.name not in exposed_names:
                lines.append(f"[tool {call.name}] no expuesta para este subagente.")
                messages.append(result_message(call, "Tool no expuesta para este subagente.", is_error=True))
                continue
            sanitized = _sanitize_tool_arguments(call)
            key = (call.name, json.dumps(sanitized, sort_keys=True, ensure_ascii=False))
            if key in seen_reads and not tool_has_side_effects(registry, call.name):
                messages.append(
                    result_message(
                        call,
                        "Esta lectura ya termino; usa la observacion anterior y continua con el objetivo pendiente.",
                        is_error=True,
                    )
                )
                continue
            try:
                tool_result = registry.execute(
                    call.name,
                    _source="subagent",
                    _job_id=parent_job_id or "",
                    **sanitized,
                )
            except Exception:  # noqa: BLE001 - execute encapsula; doble red de seguridad
                lines.append(f"[tool {call.name}] fallo.")
                messages.append(result_message(call, "La ejecucion de la tool fallo.", is_error=True))
                continue
            calls_used += 1
            if tool_result.status == "ok":
                if tool_has_side_effects(registry, call.name):
                    seen_reads.clear()
                else:
                    seen_reads.add(key)
            # El contrato de tools_used del runner valida NOMBRES limpios contra
            # el allowlist; el estado de cada llamada queda como evidencia en el
            # transcript (findings del payload final).
            if call.name not in executed:
                executed.append(call.name)
            observation = redact_sensitive_text(str(tool_result.output))[:_SUBAGENT_OBSERVATION_MAX_CHARS]
            if len(str(tool_result.output)) > _SUBAGENT_OBSERVATION_MAX_CHARS:
                ref = retain_observation(str(tool_result.output))
                observation += (
                    f"\n[Observación paginada: {ref.obs_id}]" if ref is not None else "\n[Observación recortada]"
                )
            if tool_result.status != "ok":
                observation = f"[{tool_result.status}: {tool_result.blocked_reason}] {observation}"
                blocked_notes.append(
                    f"tool {call.name} no ejecutada: {tool_result.status} ({tool_result.blocked_reason})"
                )
            _record_subagent_test_result(
                test_evidence_sink,
                task_role=task_role,
                call_name=call.name,
                sanitized=sanitized,
                tool_result=tool_result,
                base_revision=base_revision,
                project_root=project_root,
                target_paths=target_paths,
            )
            tool_message_indexes.append(len(messages))
            messages.append(result_message(call, observation, is_error=tool_result.status != "ok"))
            lines.append(f"[tool {call.name}] {observation[:400]}")
    messages = _rebalance_tool_observations(messages, tool_message_indexes)
    return "\n".join(lines), executed, calls_used, blocked_notes, messages


def patcher_file_reader(patcher) -> FileReader | None:
    """Lee archivos del proyecto del patcher, acotado y dentro del root sin cruzar enlaces."""
    context = getattr(patcher, "project_context", None)
    if context is None:
        return None

    def read(path: str) -> str | None:
        try:
            root = context.profile.root_path.resolve()
            candidate = Path(path)
            if not candidate.is_absolute():
                rel = str(path).replace("\\", "/").strip()
                assert_lexical_chain_clean(root, rel)
                resolved = (root / candidate).resolve()
            else:
                resolved = candidate.resolve()
                if not resolved.is_relative_to(root):
                    return None
                rel = resolved.relative_to(root).as_posix()
                assert_lexical_chain_clean(root, rel)
            if not resolved.is_relative_to(root) or not resolved.is_file():
                return None
            if is_link_or_reparse_point(resolved):
                return None
            if resolved.stat().st_size > _REPAIR_FILE_MAX_CHARS:
                return None
            return resolved.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError, MutationPathChangedError):
            return None

    return read


def _search_window_excerpt(task: SubAgentTask, patch: dict, file_reader: FileReader | None, radius: int = 15) -> str:
    """Lineas reales +/- radius alrededor del primer bloque SEARCH del patch,
    numeradas con el mismo formato que read_file; vacio si no hay de donde leer."""
    if file_reader is None:
        return ""
    for change in patch.get("changes") or []:
        if not isinstance(change, dict):
            continue
        path = str(change.get("path") or "")
        edits = change.get("edits")
        if not path or not isinstance(edits, list):
            continue
        if _path_escapes_scope(path, task.workspace_scope):
            continue
        first_edit = next((e for e in edits if isinstance(e, dict) and str(e.get("search") or "").strip()), None)
        if first_edit is None:
            continue
        text = file_reader(path)
        if not text:
            return ""
        lines = text.splitlines()
        anchor = next((line for line in str(first_edit.get("search")).splitlines() if line.strip()), "")
        anchor_index = 0
        if anchor:
            anchor_index = next(
                (i for i, real in enumerate(lines) if " ".join(real.split()) == " ".join(anchor.split())),
                0,
            )
        start = max(0, anchor_index - radius)
        end = min(len(lines), anchor_index + radius + 1)
        return f"[{path}]\n" + render_numbered_lines(lines[start:end], start + 1)
    return ""


def _patch_repair_message(
    task: SubAgentTask, payload: dict, failed: dict, file_reader: FileReader | None
) -> str | None:
    """Mensaje de reparacion: errores del materializador + lineas reales."""
    patch = payload.get("proposed_patch")
    if not isinstance(patch, dict):
        return None
    errors = [
        str(f)[len("proposed_patch descartado: ") :]
        for f in (failed.get("findings") or [])
        if str(f).startswith("proposed_patch descartado: ")
    ]
    if not errors:
        return None
    sections = [
        "Tu proposed_patch no se pudo materializar: el bloque SEARCH no coincide literalmente con el archivo.",
        "Errores del materializador (incluyen las lineas reales mas parecidas):\n" + "\n".join(errors)[:4000],
    ]
    excerpt = _search_window_excerpt(task, patch, file_reader)
    if excerpt:
        sections.append("Lineas reales alrededor de la zona a editar (copia el SEARCH literal de aqui):\n" + excerpt)
    sections.append(
        "Corrige el bloque search de cada edit (misma indentacion, copia literal) y responde de nuevo "
        "SOLO el objeto JSON con el formato pedido (summary, findings, artifact_refs, tools_used y proposed_patch)."
    )
    return "\n\n".join(sections)


def _materialize_with_retry(
    task: SubAgentTask,
    payload: dict,
    materializer: PatchMaterializer | None,
    *,
    model_caller,
    model_alias: str,
    max_retries: int,
    base_messages: list,
    raw_response: str,
    file_reader: FileReader | None,
) -> dict:
    """Materializa los edits; si fallan, ofrece UNA ronda de auto-reparacion
    con las lineas reales del archivo antes de descartar el trabajo."""
    first = _materialize_edits(task, payload, materializer)
    if "proposed_patch" in first or max_retries < 1:
        return first
    repair_user = _patch_repair_message(task, payload, first, file_reader)
    if repair_user is None:
        return first
    retry = call_json_model_with_retries(
        model_caller=model_caller,
        messages=[
            *base_messages,
            {"role": "assistant", "content": redact_sensitive_text(raw_response, 1200)},
            {"role": "user", "content": repair_user},
        ],
        model_alias=model_alias,
        task_reason=f"subagent:{task.role}:patch_repair",
        max_retries=1,
        validate_payload=_validate_subagent_report,
    )
    retry_payload = retry.payload
    if not (
        isinstance(retry_payload, dict)
        and isinstance(retry_payload.get("proposed_patch"), dict)
        and _has_edits(retry_payload["proposed_patch"])
    ):
        return first
    second = _materialize_edits(task, retry_payload, materializer)
    if "proposed_patch" not in second:
        return first
    # Patch recuperado: conservar la evidencia medida del intento original y
    # retirar los findings de descarte que ya no aplican.
    findings = [str(f) for f in (first.get("findings") or []) if not str(f).startswith("proposed_patch descartado:")]
    findings.extend(str(f) for f in (second.get("findings") or []))
    findings.append("proposed_patch recuperado tras una ronda de reparacion")
    tools = [str(t) for t in (second.get("tools_used") or [])]
    for name in list(first.get("tools_used") or []):
        if name not in tools:
            tools.append(name)
    return {**second, "findings": findings, "tools_used": tools}


def build_model_subagent_executor(
    model_caller,
    *,
    model_alias: str = "local_fast",
    max_retries: int = 1,
    patch_materializer: PatchMaterializer | None = None,
    tool_registry=None,
    file_reader: FileReader | None = None,
    evidence_brief: str = "",
    max_tool_iterations: int = _SUBAGENT_MAX_TOOL_ITERATIONS,
    max_tool_calls: int = _SUBAGENT_MAX_TOOL_CALLS,
    project_root: Path | None = None,
    observe_usage: SubagentUsageObserver | None = None,
    wrap_registry_view: bool = False,
    budget=None,
) -> SubAgentExecutor:
    """Construye un ejecutor de subagente REAL sobre el `model_caller` del runtime.

    Usa el mismo seam JSON que planner/decider (`call_json_model_with_retries`),
    asi que el enforcement, el aislamiento de contexto y el merge de subagents son
    reales end-to-end (no fakes). Devuelve un dict crudo que `SubAgentRunner.run`
    valida y acota.

    Cuando el alias dispone de transporte de tools, hay registry y el task trae
    allowlist, el ejecutor corre primero un mini-loop de recoleccion con
    evidencia real (``tools_used`` pasa de auto-reporte a ejecucion medida).
    Continuidad de evidencia (#0220): el informe final JSON razona sobre la
    conversacion COMPLETA del mini-loop (eco del assistant + observaciones
    rebalanceadas al presupuesto colectivo), no sobre un resumen truncado.
    """

    def _execute(task: SubAgentTask, context_preview: str, allowed_tools: tuple) -> dict:
        call_number = 0

        def observed_call(messages: list, alias: str, **kwargs):
            nonlocal call_number
            assert observe_usage is not None
            call_number += 1
            phase = str(kwargs.get("task_reason", "")).rsplit(":", 1)[-1]
            phase = "tools" if not phase else "patch_repair" if phase == "patch_repair" else "report"
            try:
                response = model_caller.call_model(messages, alias, **kwargs)
            except Exception:
                observe_usage(task, call_number, phase, None, 0)
                raise
            estimate = estimate_tokens_for_messages(messages) + estimate_tokens(getattr(response, "response", response))
            observe_usage(task, call_number, phase, response, estimate)
            return response

        caller = model_caller if observe_usage is None else SimpleNamespace(call_model=observed_call)
        raise_if_cancelled()
        reason = budget.execution_cutoff() if budget is not None else ""
        if reason:
            return {
                "status": "blocked",
                "blocked_reason": reason,
                "summary": "Presupuesto compartido agotado.",
                "findings": [],
                "artifact_refs": [],
                "tools_used": [],
            }
        effective_registry = tool_registry
        effective_allowed = tuple(allowed_tools)
        if effective_registry is not None and wrap_registry_view and task.is_explorer:
            if not isinstance(effective_registry, ScopedToolRegistryView):
                effective_registry = ScopedToolRegistryView(
                    effective_registry,
                    allowed_tools=effective_allowed or EXPLORER_ALLOWED_TOOLS,
                    read_only=True,
                    workspace_scope=task.workspace_scope,
                    job_id=task.parent_job_id,
                )
            effective_allowed = tuple(t for t in effective_allowed if t in EXPLORER_ALLOWED_TOOLS)
        tools_line = ", ".join(effective_allowed) if effective_allowed else "(solo lectura/razonamiento)"
        system = (
            f"Eres un subagente Nexo con rol '{task.role}' y un objetivo acotado, con contexto "
            f"aislado. Tools permitidas: {tools_line}. NO puedes aplicar cambios directamente; si "
            f"propones un patch, va a la aprobacion del job padre. " + _OUTPUT_INSTRUCTION
        )
        user = task.objective.strip()
        output_instruction = _OUTPUT_INSTRUCTION
        if task.delegation_contract is not None:
            output_instruction = _OUTPUT_INSTRUCTION.removesuffix("No incluyas nada mas.") + (
                "Incluye delivery_state ('delivered' solo al entregar todo el encargo, o 'not_delivered') "
                "y limits (lista de limites y requisitos pendientes). "
                "No puedes aprobar tu propia entrega ni certificar pruebas por declaracion."
            )
            system = system.removesuffix(_OUTPUT_INSTRUCTION) + output_instruction
            requirements = task.delegation_contract.requirements
            user += "\n\nRequisitos congelados por el padre:\n" + "\n".join(
                f"- {item.requirement_id}: {item.description} (evidencia: {item.required_evidence})"
                for item in requirements
            )
        if context_preview.strip():
            user += "\n\nContexto adjunto (ya redactado):\n" + context_preview
        if evidence_brief.strip():
            user += "\n\nPizarra del padre (ya redactada):\n" + evidence_brief.strip()
        executed: list[str] = []
        blocked_notes: list[str] = []
        measured = False
        loop_messages: list | None = None
        test_evidence_sink: list[JsonDict] = []
        target_paths = (
            task.delegation_contract.target_paths if task.delegation_contract is not None else task.workspace_scope
        )
        token_counter = [0]
        if (
            effective_allowed
            and effective_registry is not None
            and _provider_has_tool_transport(model_caller, model_alias)
        ):
            tools = _tool_definitions_for(effective_registry, effective_allowed)
            if tools:
                measured = True
                _transcript, executed, _used, blocked_notes, loop_messages = _run_tool_mini_loop(
                    caller,
                    model_alias=model_alias,
                    registry=effective_registry,
                    tools=tools,
                    system=system,
                    user=user,
                    max_tool_iterations=max_tool_iterations,
                    max_tool_calls=max_tool_calls,
                    parent_job_id=task.parent_job_id,
                    task_role=task.role,
                    base_revision=task.base_revision,
                    project_root=project_root,
                    target_paths=target_paths,
                    test_evidence_sink=test_evidence_sink,
                    budget=budget,
                    token_counter=token_counter,
                )
        if loop_messages is not None:
            final_messages: list = [
                *loop_messages,
                {"role": "user", "content": "Ahora redacta tu informe final. " + output_instruction},
            ]
        else:
            final_messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ]
        raise_if_cancelled()
        reason = budget.execution_cutoff() if budget is not None else ""
        if reason:
            return {
                "status": "blocked",
                "blocked_reason": reason,
                "summary": "Presupuesto compartido agotado antes del informe.",
                "tools_used": executed,
                "tokens_used": token_counter[0],
            }
        result = call_json_model_with_retries(
            model_caller=caller,
            messages=final_messages,
            model_alias=model_alias,
            task_reason=f"subagent:{task.role}",
            max_retries=max_retries,
            validate_payload=_validate_subagent_report,
        )
        total_tokens = token_counter[0] + int(getattr(result, "estimated_tokens", 0) or 0)
        payload = result.payload
        if isinstance(payload, dict):
            claimed_authority = any(key in payload for key in RESERVED_CHILD_AUTHORITY_FIELDS)
            payload = {k: v for k, v in payload.items() if k not in RESERVED_CHILD_AUTHORITY_FIELDS}
            if measured:
                # Con el mini-loop disponible tools_used es evidencia medida: un modelo que declaro tools que no uso
                # no puede darlas por ejecutadas; si no declaro tools y no uso tools, una entrega libre sigue valida.
                reported = payload.get("tools_used")
                declared = [name for name in reported if isinstance(name, str)] if isinstance(reported, list) else []
                discarded = [name for name in declared if name not in executed]
                payload = {**payload, "tools_used": list(executed)}
                if not executed and discarded:
                    blocked_notes.append(
                        "[sin evidencia] El subagente declaro herramientas que no ejecuto aunque las tenia disponibles: "
                        + ", ".join(discarded)
                        + "."
                    )
                elif discarded:
                    blocked_notes.append(
                        "[auto-reporte descartado] Declaro herramientas que no ejecuto: " + ", ".join(discarded) + "."
                    )
            if blocked_notes:
                findings = payload.get("findings")
                merged_findings = list(findings) if isinstance(findings, list) else []
                merged_findings.extend(blocked_notes)
                payload = {**payload, "findings": merged_findings}
            materialized = _materialize_with_retry(
                task,
                payload,
                patch_materializer,
                model_caller=caller,
                model_alias=model_alias,
                max_retries=max_retries,
                base_messages=final_messages,
                raw_response=result.raw_response,
                file_reader=file_reader,
            )
            materialized = {k: v for k, v in materialized.items() if k not in RESERVED_CHILD_AUTHORITY_FIELDS}
            if claimed_authority:
                materialized["_child_claimed_authority"] = True
            if test_evidence_sink:
                materialized["_runtime_test_evidence"] = list(test_evidence_sink)
            return {**materialized, "tokens_used": total_tokens}
        raise InvalidSubagentOutputError(tuple(executed))

    return _execute


def _reconcile_subagent_wave(
    results: list[SubAgentResult],
    tasks: tuple[SubAgentTask, ...],
    project_root: Path,
) -> tuple[list[SubAgentResult], list[str]]:
    from nexo.subagent_staging import StagedSubAgentProposal, reconcile_staged_proposals

    staged = [
        StagedSubAgentProposal.from_dict(result.staged_proposal)
        for result in results
        if result.status == "completed" and result.staged_proposal is not None
    ]
    if not staged:
        return results, []
    reconciled = reconcile_staged_proposals(staged, project_root=project_root)
    accepted = {proposal.subagent_id for proposal in reconciled.accepted_proposals}
    staged_ids = {proposal.subagent_id for proposal in staged}
    composed = [proposal for proposal in reconciled.accepted_proposals if proposal.subagent_id not in staged_ids]
    composed_ids = {source for proposal in composed for source in proposal.dependencies}
    reviewed: list[SubAgentResult] = []
    for result in results:
        if result.task_id not in staged_ids or result.task_id in accepted:
            reviewed.append(result)
            continue
        if result.task_id in composed_ids:
            reviewed.append(
                replace(
                    result,
                    proposed_patch=None,
                    staged_proposal=None,
                    patch_digest="",
                    test_evidence=(),
                    delivery_state="not_delivered",
                    blocked_reason="superseded_by_reconciled_proposal",
                )
            )
        else:
            reviewed.append(
                replace(
                    result,
                    status="blocked",
                    proposed_patch=None,
                    staged_proposal=None,
                    patch_digest="",
                    test_evidence=(),
                    delivery_state="not_delivered",
                    blocked_reason="staging_reconciliation_required",
                )
            )
    for proposal in composed:
        task_id = new_job_id("sub")
        synthetic = replace(proposal, subagent_id=task_id)
        contract = next(task.delegation_contract for task in tasks if task.task_id in proposal.dependencies)
        reviewed.append(
            SubAgentResult(
                task_id=task_id,
                role="parent",
                status="completed",
                delivery_state="delivered",
                proposed_patch=synthetic.proposed_patch,
                staged_proposal=synthetic.to_dict(),
                patch_digest=patch_digest(synthetic.proposed_patch),
                summary="Propuesta compuesta para revisión del padre.",
                audit_log=("staging=reconciled",),
                delegation_id=contract.delegation_id if contract is not None else "",
                contract_digest=str(contract.to_dict()["contract_digest"]) if contract is not None else "",
                base_revision=contract.base_revision if contract is not None else None,
                receipt_id=f"{contract.delegation_id}:{task_id}" if contract is not None else "",
            )
        )
    return reviewed, list(reconciled.conflict_details)


def run_subagents(
    *,
    tasks: tuple[SubAgentTask, ...],
    model_caller,
    context_store=None,
    profile_registry: AgentProfileRegistry | None = None,
    parent_artifacts: JsonDict | None = None,
    model_alias: str = "local_fast",
    max_concurrency: int | None = None,
    patch_materializer: PatchMaterializer | None = None,
    tool_registry=None,
    file_reader: FileReader | None = None,
    evidence_brief: str = "",
    project_root: Path | None = None,
    observe_usage: SubagentUsageObserver | None = None,
    wrap_registry_view: bool = False,
    budget=None,
    cancel_event: threading.Event | None = None,
    staging_mode: str = "",
    parent_risk_profile: str = "safe_auto",
) -> dict:
    """Corre los subagents con el ejecutor REAL y devuelve deltas de artefactos.

    Devuelve {"results": [SubAgentResult.to_dict()...], "artifacts_delta": delta, "artifacts": ...}.
    Por defecto no reenvia `parent_artifacts` completo: `artifacts_delta` contiene
    unicamente los artefactos producidos por este lote.
    """
    from nexo.config import Settings
    from nexo.subagent_orchestration import WaveSubAgentScheduler, compute_effective_concurrency

    if not tasks:
        empty_artifacts = dict(parent_artifacts) if parent_artifacts is not None else {}
        return {"results": [], "artifacts_delta": {}, "artifacts": empty_artifacts}
    settings = Settings()
    resolved_concurrency = compute_effective_concurrency(
        requested=max_concurrency if max_concurrency is not None else settings.subagent_default_concurrency,
    )
    runner = SubAgentRunner(profile_registry=profile_registry, context_store=context_store)
    scheduler = WaveSubAgentScheduler(
        runner,
        max_concurrency=resolved_concurrency,
        budget=budget,
        cancel_event=cancel_event if cancel_event is not None else current_cancel_event(),
    )
    execute_fn = build_model_subagent_executor(
        model_caller,
        model_alias=model_alias,
        patch_materializer=patch_materializer,
        tool_registry=tool_registry,
        file_reader=file_reader,
        evidence_brief=evidence_brief,
        project_root=project_root,
        observe_usage=observe_usage,
        wrap_registry_view=wrap_registry_view,
        budget=budget,
    )

    def execute_task(task: SubAgentTask, preview: str, allowed: tuple) -> dict:
        if task.is_explorer or not staging_mode:
            return execute_fn(task, preview, allowed)
        if project_root is None:
            return {"status": "blocked", "blocked_reason": "staging_root_required"}

        from nexo.subagent_staging import run_implementer_in_staging

        return run_implementer_in_staging(
            task,
            project_root=project_root,
            parent_registry=tool_registry,
            parent_mission_mode=staging_mode,
            parent_risk_profile=parent_risk_profile,
            context_preview=preview,
            model_caller=model_caller,
            model_alias=model_alias,
            observe_usage=observe_usage,
        ).to_dict()

    results = list(scheduler.run_waves(tasks, execute_fn=execute_task).results)
    conflicts: list[str] = []
    if project_root is not None and staging_mode:
        results, conflicts = _reconcile_subagent_wave(results, tasks, project_root)
    artifacts_delta = build_subagent_delta(results)
    artifacts = merge_into_parent(dict(parent_artifacts), results) if parent_artifacts is not None else artifacts_delta
    return {
        "results": [r.to_dict() for r in results],
        "artifacts_delta": artifacts_delta,
        "artifacts": artifacts,
        **({"reconciliation_conflicts": conflicts} if conflicts else {}),
    }


def build_subagent_tasks(
    *,
    roles: tuple[str, ...],
    parent_job_id: str,
    objective: str,
    profile_registry: AgentProfileRegistry,
    context_item_ids: tuple[str, ...] = (),
    workspace_scope: tuple[str, ...] = (),
    depends_on: tuple[str, ...] = (),
    read_only: bool | None = None,
) -> tuple[SubAgentTask, ...]:
    """Construye tasks desde roles (perfiles existentes). Roles desconocidos se omiten."""
    tasks: list[SubAgentTask] = []
    for role in roles:
        try:
            profile = profile_registry.get(role)
        except KeyError:
            continue
        tasks.append(
            SubAgentTask.from_profile(
                profile,
                parent_job_id=parent_job_id,
                objective=objective,
                context_item_ids=context_item_ids,
                workspace_scope=workspace_scope,
                depends_on=depends_on,
                read_only=read_only,
            )
        )
    return tuple(tasks)
