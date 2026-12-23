"""Render legible de `nexo status` (paridad de uso con la barra de estado Desktop).

Lee el RuntimeSnapshot persistido y, para texto, la configuracion local de
modelo. El render recibe estas proyecciones sin consultar el backend.

``color=False`` (default) emite texto plano para pipes y tests; la CLI pasa
``color=True`` solo con TTY y sin NO_COLOR, con los tokens semanticos de
nexo/terminal_theme.py (misma fuente que el tema de las caras terminales).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from nexo.terminal_theme import current_theme, paint

if TYPE_CHECKING:
    from nexo.config import Settings
    from nexo.runtime.state import RuntimeSnapshot


def read_status(*, include_model: bool) -> tuple[dict[str, object], dict[str, object]]:
    """Lee el estado durable sin construir el engine ni arrancar el runtime."""
    from nexo.config import Settings
    from nexo.egress_policy import assess_egress_posture
    from nexo.engine_creation import resolve_status_storage

    settings = Settings()
    workspace, data_dir, conversation_id = resolve_status_storage(settings)
    payload = _read_runtime_snapshot(data_dir).to_dict()
    posture = assess_egress_posture(
        privacy_mode=settings.model_privacy_mode,
        allow_cloud_fallback=settings.allow_cloud_fallback,
        web_search_backend=settings.web_search_backend,
        web_search_url=settings.web_search_url,
        ollama_base_url=settings.ollama_base_url,
        risk_profile=settings.risk_profile,
        isolation=None,
        daemon_contained=False,
    )
    payload.update(conversation_id=conversation_id, workspace=str(workspace), egress_policy=posture.to_dict())
    model = _read_model_config(settings, workspace, data_dir) if include_model else {}
    return payload, model


def _read_runtime_snapshot(data_dir: Path) -> RuntimeSnapshot:
    from nexo.runtime.state import RuntimeSnapshot

    if not (data_dir / "jobs").is_dir():
        return RuntimeSnapshot()

    from nexo.conflict_resolution import ConflictResolutionManager
    from nexo.operational_memory import OperationalMemory
    from nexo.runtime.product_state import RuntimeProductStateMixin
    from nexo.runtime.reporting import RuntimeReportingMixin
    from nexo.runtime.scheduler import RuntimeScheduler
    from nexo.runtime.storage import JobStore

    class ReadonlyMemory(OperationalMemory):
        def _save(self) -> None:
            # El ranking puede expirar patrones en memoria; status no los persiste.
            pass

    class StatusReader(RuntimeReportingMixin, RuntimeProductStateMixin):
        active_job_id = ""
        last_tick_at = ""
        last_error = ""

        def __init__(self) -> None:
            self.job_store = JobStore.for_data_dir(data_dir)
            self.scheduler = RuntimeScheduler(
                ReadonlyMemory.for_data_dir(data_dir),
                conflict_resolution=ConflictResolutionManager.for_data_dir(data_dir),
            )

    return StatusReader().get_status()


def _read_model_config(settings: Settings, workspace: Path, data_dir: Path) -> dict[str, object]:
    from nexo.model_config_manager import ModelConfigManager

    try:
        registry = ModelConfigManager.from_settings(settings, project_root=workspace, data_dir=data_dir).load_registry()
    except (OSError, ValueError):
        return {}
    selection = registry.selection
    alias = selection.default_backend
    profile = registry.get(alias)
    return {
        "selection": {"mode": selection.mode},
        "active": {"alias": alias, "provider": profile.provider if profile else ""},
    }


def _clip(text: object, max_chars: int) -> str:
    rendered = " ".join(str(text or "").split())
    if len(rendered) > max_chars:
        return rendered[: max_chars - 3] + "..."
    return rendered


def _number(value: object) -> int:
    return int(value or 0) if isinstance(value, (int, float, str)) else 0


def status_identity(engine: object) -> dict[str, str | None]:
    """Que describe el estado: la conversacion y la carpeta de trabajo de su runtime.

    ``None`` cuando el engine no lo expone (runtime de proyecto sin conversacion).
    """
    scope = getattr(engine, "conversation_scope", None)
    conversation_id = str(getattr(scope, "conversation_id", "") or "") or None
    profile = getattr(getattr(engine, "project_context", None), "profile", None)
    root = getattr(profile, "root_path", None)
    return {"conversation_id": conversation_id, "workspace": str(root) if root else None}


def render_status_text(
    payload: dict[str, object],
    *,
    model_runtime: dict[str, object] | None = None,
    color: bool = False,
) -> str:
    """Estado runtime en texto: misiones, aprobaciones, mision activa, modelo."""
    theme = current_theme()

    def styled(text: str, hex_color: str, *, bold: bool = False) -> str:
        return paint(text, hex_color, bold=bold, enabled=color)

    heading = lambda text: styled(text, theme.accent, bold=True)  # noqa: E731

    def count(label: str, key: str, warn_if_positive: bool = False) -> str:
        value = _number(payload.get(key))
        colored = styled(str(value), theme.warn if warn_if_positive and value else theme.text)
        return f"{label}={colored}"

    lines: list[str] = [heading("Nexo Status")]
    conversation_id = str(payload.get("conversation_id") or "")
    if conversation_id:
        workspace = _clip(payload.get("workspace") or "", 80)
        lines.append(styled(f"Conversacion: {conversation_id}" + (f" ({workspace})" if workspace else ""), theme.dim))
    lines.append("Misiones")
    lines.append(
        "  "
        f"{count('activas', 'running_count')} {count('en_cola', 'queued_count')} "
        f"{count('bloqueadas', 'blocked_count', warn_if_positive=True)} "
        f"{count('completadas', 'completed_count')}"
    )
    pending = _number(payload.get("pending_approvals_count"))
    pending_color = theme.warn if pending else theme.ok
    lines.append("Aprobaciones")
    lines.append(f"  pendientes={styled(str(pending), pending_color)}")

    active_job = str(payload.get("active_job_id") or "")
    if active_job:
        lines.append("Mision activa")
        objective = _clip(payload.get("active_objective") or "(sin objetivo)", 80)
        lines.append(f"  objetivo: {objective}")
        lines.append(
            "  "
            f"estado={_clip(payload.get('active_status') or 'n/a', 24)} "
            f"fase={_clip(payload.get('active_phase') or 'n/a', 24)} "
            f"progreso={_number(payload.get('progress_percent'))}%"
        )
        next_action = str(payload.get("next_action") or "")
        if next_action:
            lines.append(f"  siguiente: {_clip(next_action, 80)}")

    last_error = str(payload.get("last_error") or "")
    if last_error:
        lines.append(styled(f"Ultimo error: {_clip(last_error, 100)}", theme.bad))

    runtime = model_runtime or {}
    active_value = runtime.get("active")
    active = active_value if isinstance(active_value, dict) else {}
    alias = str(active.get("alias") or "")
    if alias:
        selection_value = runtime.get("selection")
        selection = selection_value if isinstance(selection_value, dict) else {}
        model_text = f"{alias} ({active.get('provider', 'n/a')}, {selection.get('mode', 'auto')})"
        lines.append("Modelo")
        lines.append(f"  {styled(model_text, theme.accent)}")

    egress = payload.get("egress_policy")
    if isinstance(egress, dict) and egress.get("sovereignty_mode"):
        lines.append("Soberania")
        lines.append(
            f"  modo={_clip(egress.get('sovereignty_mode') or 'local_first', 32)} "
            f"web={_clip(egress.get('effective_web_level') or 'off', 16)}"
        )

    hint = str(payload.get("dashboard_url_hint") or "")
    if hint:
        lines.append(styled(f"Dashboard: {hint} ({payload.get('dashboard_url_hint_status', 'unverified')})", theme.dim))
    return "\n".join(lines)
