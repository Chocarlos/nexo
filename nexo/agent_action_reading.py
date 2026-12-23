from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from nexo.project_context import READ_MANY_PER_FILE_CHARS

if TYPE_CHECKING:
    from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction


def execute_read_file(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    path = str(action.args.get("path", ""))
    max_chars = executor._clamp_read_chars(action.args.get("max_chars"), default=executor.max_read_chars)
    target, content = executor.project_context.read_text_file(path, max_chars=max_chars)
    completed = action.with_status(
        "completed",
        result={"path": str(target), "content": content, "chars": len(content)},
    )
    return ActionExecutionResult(completed, f"Archivo leido: {target}")


def execute_read_many_files(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    max_paths: int,
) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    raw_paths = action.args.get("paths", [])
    if not isinstance(raw_paths, (list, tuple)) or not raw_paths:
        raise ValueError("read_many_files requiere una lista `paths`.")
    if len(raw_paths) > max_paths:
        raise ValueError(f"read_many_files admite como maximo {max_paths} rutas.")
    outputs: list[str] = []
    rendered_paths: list[str] = []
    per_file_limit = executor._clamp_read_chars(
        action.args.get("max_chars"),
        default=min(executor.max_read_chars, READ_MANY_PER_FILE_CHARS),
    )
    aggregate_limit = executor.max_read_chars
    for raw_path in raw_paths:
        target, content = executor.project_context.read_text_file(
            str(raw_path),
            max_chars=per_file_limit,
        )
        rendered_paths.append(str(target))
        outputs.append(f"## {target}\n{content}")
        if sum(len(item) for item in outputs) >= aggregate_limit:
            outputs.append("[lectura agregada truncada]")
            break
    joined = "\n\n".join(outputs)
    if len(joined) > aggregate_limit:
        joined = f"{joined[:aggregate_limit]}\n\n[lectura agregada truncada]"
    completed = action.with_status(
        "completed",
        result={"paths": rendered_paths, "content": joined},
    )
    return ActionExecutionResult(completed, f"Se leyeron {len(rendered_paths)} archivo(s).")


def execute_list_dir(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    path = str(action.args.get("path", "")) or None
    base_path, entries = executor.project_context.list_entries(path)
    completed = action.with_status(
        "completed",
        result={"path": str(base_path), "entries": entries},
    )
    return ActionExecutionResult(completed, f"Directorio listado: {base_path}")


def execute_search_repo(
    executor: ActionExecutor,
    action: AgentAction,
    *,
    retrieval_engine_cls: Callable[..., Any],
) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.inventory is None:
        raise ValueError("Inventario no disponible para search_repo.")
    query = str(action.args.get("query", ""))
    engine = retrieval_engine_cls(executor.inventory, embedding_store=executor.embedding_store)
    package = engine.assemble(
        query=query,
        mode=str(action.args.get("mode", "programacion") or "programacion"),
        active_context="",
        max_chunks=int(action.args.get("max_chunks", 6) or 6),
        max_chars=int(action.args.get("max_chars", executor.max_output_chars) or executor.max_output_chars),
        max_tokens=1200,
    )
    completed = action.with_status(
        "completed",
        result={"selected_paths": list(package.selected_paths), "context": package.assembled_context},
    )
    return ActionExecutionResult(completed, "Busqueda local completada.")


def execute_inspect_inventory(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.inventory is None:
        raise ValueError("Inventario no disponible.")
    report = executor.inventory.build_inventory_report()
    completed = action.with_status("completed", result={"report": report[: executor.max_output_chars]})
    return ActionExecutionResult(completed, "Inventario inspeccionado.")


def execute_refresh_inventory(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.inventory is None:
        raise ValueError("Inventario no disponible.")
    snapshot = executor.inventory.refresh(
        force=bool(action.args.get("force", False)),
        paths=tuple(str(item) for item in action.args.get("paths", []) or []),
    )
    completed = action.with_status(
        "completed",
        result={"files": len(snapshot.files), "paths": list(action.args.get("paths", []) or [])},
    )
    return ActionExecutionResult(completed, "Inventario actualizado.")
