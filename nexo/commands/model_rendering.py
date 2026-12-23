from __future__ import annotations

from nexo.commands.base import CommandContext


def _dict_value(payload: dict[str, object], key: str) -> dict[str, object]:
    value = payload.get(key, {})
    return value if isinstance(value, dict) else {}


def render_model_status(context: CommandContext, *, snapshot: dict[str, object] | None = None) -> str:
    runtime_raw: object = snapshot or context.model_runtime or context.model_caller.runtime_snapshot()
    runtime = runtime_raw if isinstance(runtime_raw, dict) else {}
    selection = _dict_value(runtime, "selection")
    active = _dict_value(runtime, "active")
    alias = str(active.get("alias", ""))
    profile = context.model_registry.resolve(alias) if alias and alias in context.model_registry.aliases() else None
    lines = [
        "Modelo activo:",
        f"- Alias: {alias or 'n/a'}",
        f"- Provider: {provider_title(str(active.get('provider', '')))}",
        f"- Modo de selección: {selection.get('mode', 'auto')}",
    ]
    if profile and profile.performance_profile:
        lines.append(f"- Perfil: {profile.performance_profile}")
    if profile and profile.max_context_tokens:
        lines.append(f"- Contexto: {profile.max_context_tokens}")
    cap_profile = _dict_value(active, "capability_profile")
    if cap_profile:
        caps = cap_profile.get("capabilities", [])
        if isinstance(caps, list) and caps:
            lines.append(f"- Capacidades: {', '.join(str(item) for item in caps)}")
        lines.append(f"- Tier/Costo: {cap_profile.get('cost_tier', 'unknown')}")
    justification = _dict_value(runtime, "last_justification")
    if justification:
        lines.append(
            f"- Justificación: {justification.get('mode', 'auto')} -> {justification.get('selected_alias', alias or 'n/a')}"
        )
        if justification.get("capability_gap"):
            lines.append(f"- Brecha de capacidad: {justification.get('capability_gap')}")
    return "\n".join(lines)


def render_model_doctor(context: CommandContext) -> str:
    selection_snapshot = context.model_caller.selection_snapshot()
    selection = _dict_value(selection_snapshot, "selection") if isinstance(selection_snapshot, dict) else {}
    lines = ["Model backends:", ""]
    if context.provider_registry:
        for health in context.provider_registry.all_health():
            profile = context.model_registry.resolve(health.alias)
            title = provider_title(health.provider)
            if not profile.enabled:
                status = "[OFF]"
                state = "desactivado por configuración"
            elif health.available:
                status = "[OK]"
                state = "disponible"
            else:
                status = "[OFF]"
                state = health.error or profile.runtime_blocker() or "no disponible"
            lines.append(f"{status} {title}")
            lines.append(f"  Alias: {health.alias}")
            if health.endpoint:
                lines.append(f"  Endpoint: {health.endpoint}")
            if health.model:
                lines.append(f"  Modelo: {health.model}")
            if profile.performance_profile:
                lines.append(f"  Perfil: {profile.performance_profile}")
            if profile.max_context_tokens:
                lines.append(f"  Contexto: {profile.max_context_tokens}")
            lines.append(f"  Estado: {state}")
            lines.append("")
    lines.extend(
        [
            "Selección:",
            f"  Modo: {selection.get('mode', 'auto')}",
            f"  Backend por defecto: {selection.get('default_backend', 'local_default')}",
            f"  Runtime switching: {'activo' if selection.get('allow_runtime_switching', True) else 'desactivado'}",
        ]
    )
    justification = (
        _dict_value(selection_snapshot, "last_justification") if isinstance(selection_snapshot, dict) else {}
    )
    if justification:
        lines.append(
            f"  Justificación: {justification.get('selected_alias', 'n/a')} (permiso={'ok' if justification.get('permission_ok', True) else 'bloqueado'})"
        )
    return "\n".join(lines)


def doctor_model_backend_lines(context: CommandContext) -> list[str]:
    snapshot_raw: object = context.model_runtime or {}
    snapshot = snapshot_raw if isinstance(snapshot_raw, dict) else {}
    active = _dict_value(snapshot, "active")
    selection = _dict_value(snapshot, "selection")
    lines = [
        f"- Backend activo: {active.get('alias', 'n/a')} ({provider_title(str(active.get('provider', '')))})",
        f"- Selección de modelos: modo={selection.get('mode', 'auto')}, fallback={selection.get('allow_runtime_switching', True)}",
    ]
    if context.model_config_manager:
        lines.append(f"- user_models.yaml: {context.model_config_manager.user_file}")
    return lines


def inline_active_model(context: CommandContext) -> str:
    snapshot_raw: object = context.model_runtime or {}
    snapshot = snapshot_raw if isinstance(snapshot_raw, dict) else {}
    active = _dict_value(snapshot, "active")
    selection = _dict_value(snapshot, "selection")
    parts = [
        f"{active.get('alias', 'n/a')}",
        provider_title(str(active.get("provider", ""))),
        f"modo={selection.get('mode', 'auto')}",
    ]
    profile = None
    alias = str(active.get("alias", ""))
    if alias and context.model_registry and alias in context.model_registry.aliases():
        profile = context.model_registry.resolve(alias)
    if profile and profile.performance_profile:
        parts.append(f"perfil={profile.performance_profile}")
    return ", ".join(str(part) for part in parts if str(part).strip())


def provider_title(provider: str) -> str:
    normalized = str(provider or "").strip().lower()
    if normalized == "ollama":
        return "Ollama"
    if normalized == "llamacpp":
        return "llama.cpp"
    if normalized.startswith("openai"):
        return "OpenAI-compatible"
    return provider or "n/a"


def profile_target_alias(context: CommandContext) -> str:
    runtime_raw: object = context.model_runtime or {}
    runtime = runtime_raw if isinstance(runtime_raw, dict) else {}
    selection = _dict_value(runtime, "selection")
    default_backend = str(selection.get("default_backend", "") or "")
    if default_backend:
        return default_backend
    if context.model_registry and "local_cpp" in context.model_registry.aliases():
        return "local_cpp"
    return "local_default"
