from __future__ import annotations

from pathlib import Path

from nexo.commands.base import CommandResult
from nexo.licensing import CLEAR_LICENSE_TOKEN, default_license_service


def handle_license_command(user_input: str) -> CommandResult:
    parts = user_input.strip().split()
    action = parts[1].lower() if len(parts) > 1 else "status"
    service = default_license_service()
    if action == "status":
        snapshot = service.status().to_dict()
        rendered = render_license_status(snapshot)
        return CommandResult(
            handled=True,
            user_message=rendered,
            memory_note="Se consulto el estado de licencia local.",
            context_note=rendered,
        )
    if action in {"activation", "fingerprint"}:
        payload = service.activation_request()
        rendered = render_activation_request(payload)
        return CommandResult(
            handled=True,
            user_message=rendered,
            memory_note="Se consulto el fingerprint local para activacion offline.",
            context_note=rendered,
        )
    if action == "import":
        if len(parts) < 3:
            return CommandResult(
                handled=True,
                user_message="Uso: /license import <ruta-al-archivo-json>",
            )
        path = Path(" ".join(parts[2:])).expanduser()
        try:
            raw_license = path.read_text(encoding="utf-8")
            snapshot = service.import_license_text(raw_license).to_dict()
        except FileNotFoundError:
            return CommandResult(handled=True, user_message=f"No encontre el archivo de licencia: {path}")
        except OSError as exc:
            return CommandResult(handled=True, user_message=f"No pude leer la licencia: {exc}")
        except ValueError as exc:
            return CommandResult(handled=True, user_message=f"Licencia rechazada: {exc}")
        rendered = "Licencia importada.\n" + render_license_status(snapshot)
        return CommandResult(
            handled=True,
            user_message=rendered,
            memory_note="Se importo una licencia local firmada.",
            context_note=rendered,
        )
    if action == "clear":
        token = parts[2] if len(parts) > 2 else ""
        try:
            payload = service.clear_license(token)
        except ValueError as exc:
            return CommandResult(handled=True, user_message=f"No se limpio la licencia: {exc}")
        cleared = "si" if payload.get("cleared") else "no habia licencia"
        rendered = f"Licencia local limpiada: {cleared}."
        return CommandResult(handled=True, user_message=rendered, memory_note="Se limpio la licencia local.")
    return CommandResult(handled=True, user_message=license_usage())


def _kv_line(label: str, value: object, *, color: bool) -> str:
    """Linea `- Etiqueta: valor` con la etiqueta atenuada (tokens del tema)."""
    from nexo.terminal_theme import current_theme, paint

    rendered_label = paint(f"- {label}:", current_theme().dim, enabled=color)
    return f"{rendered_label} {value}"


def render_license_status(snapshot: dict[str, object], *, color: bool = False) -> str:
    """Estado de licencia legible.

    ``color=False`` (default) emite texto plano: es el contrato del comando
    de chat /license y de tests. La CLI pasa ``color=True`` (solo TTY y sin
    NO_COLOR) para resaltar cabecera y etiquetas con el tema Nexo.
    """
    from nexo.terminal_theme import current_theme, paint

    entitlements = _object_dict(snapshot.get("entitlements"))
    features = _object_dict(entitlements.get("features"))
    limits = _object_dict(entitlements.get("limits"))
    enabled = sorted(str(key) for key, value in features.items() if value)
    disabled = sorted(str(key) for key, value in features.items() if not value)
    raw_messages = snapshot.get("messages")
    messages = [str(item) for item in raw_messages] if isinstance(raw_messages, list) else []
    verification = _object_dict(snapshot.get("verification"))
    enforcement = _object_dict(snapshot.get("enforcement"))
    lines = [
        paint("Licencia local", current_theme().accent, bold=True, enabled=color),
        _kv_line("Estado", snapshot.get("status") or "free", color=color),
        _kv_line("Tipo de licencia", snapshot.get("license_type") or "free", color=color),
        _kv_line("Edicion efectiva", snapshot.get("effective_edition") or "free", color=color),
        _kv_line("Edicion declarada", snapshot.get("edition") or "free", color=color),
        _kv_line("Fuente", snapshot.get("source") or "default_free", color=color),
        _kv_line("Enforcement", enforcement.get("mode") or "advisory", color=color),
        _kv_line("Local-first", "si" if snapshot.get("local_first", True) else "no", color=color),
        _kv_line("Degradado a Free", "si" if snapshot.get("degraded_to_free") else "no", color=color),
    ]
    if snapshot.get("license_id"):
        lines.append(_kv_line("License ID", snapshot.get("license_id"), color=color))
    if snapshot.get("expires_at"):
        lines.append(_kv_line("Expira", snapshot.get("expires_at"), color=color))
    if verification:
        lines.append(_kv_line("Verificacion", verification.get("signature") or "unknown", color=color))
    if limits:
        rendered_limits = ", ".join(f"{key}={value}" for key, value in sorted(limits.items()))
        lines.append(_kv_line("Limites", rendered_limits, color=color))
    if enabled:
        lines.append(_kv_line("Features activas", ", ".join(enabled), color=color))
    if disabled:
        lines.append(_kv_line("Features no activas", ", ".join(disabled), color=color))
    if messages:
        lines.append(_kv_line("Mensajes", " | ".join(str(item) for item in messages), color=color))
    return "\n".join(lines)


def _object_dict(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def license_usage() -> str:
    return "\n".join(
        [
            "Uso de /license:",
            "- /license status",
            "- /license activation",
            "- /license import <ruta-al-archivo-json>",
            f"- /license clear {CLEAR_LICENSE_TOKEN}",
        ]
    )


def render_activation_request(payload: dict[str, object], *, color: bool = False) -> str:
    """Solicitud de activacion offline legible (color solo en CLI con TTY)."""
    from nexo.terminal_theme import current_theme, paint

    return "\n".join(
        [
            paint("Activacion offline", current_theme().accent, bold=True, enabled=color),
            _kv_line("Schema", payload.get("schema"), color=color),
            _kv_line("Version", payload.get("version"), color=color),
            _kv_line("Fingerprint", payload.get("installation_id_sha256"), color=color),
            _kv_line("Campo de licencia", payload.get("binding_field"), color=color),
        ]
    )
