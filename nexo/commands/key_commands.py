from __future__ import annotations

import os
from collections.abc import Iterable
from typing import Any

from nexo.commands.base import CommandContext, CommandResult


def handle_keys_command(raw_input: str, context: CommandContext) -> CommandResult:
    """Secure cloud credential workflow: list, set, delete, test."""
    from nexo import credentials as creds

    parts = raw_input.split()
    action = parts[1].lower() if len(parts) > 1 else "list"
    store = creds.default_credential_store()

    if action in {"list", "status"}:
        return CommandResult(
            handled=True,
            user_message=render_keys_list(store, context),
            memory_note="Se consulto el estado de credenciales cloud (enmascarado).",
        )

    if action in {"set", "add", "edit", "update"}:
        if len(parts) < 3:
            return CommandResult(handled=True, user_message=keys_usage())
        name = parts[2].strip()
        name_issue = creds.validate_credential_name(name)
        if name_issue:
            return CommandResult(handled=True, user_message=f"No se guardo la credencial: {name_issue}")
        value = parts[3] if len(parts) > 3 else prompt_key_secret(name)
        if not value:
            return CommandResult(
                handled=True,
                user_message=(
                    "No se recibio ninguna credencial. "
                    "Usa /keys set <NOMBRE> y escribe el valor cuando se pida (entrada oculta)."
                ),
            )
        prev = store.get(name) if store.has(name) else None
        previous = prev or None
        try:
            info = store.set(name, value)
        except ValueError as exc:
            return CommandResult(handled=True, user_message=f"No se guardo la credencial: {exc}")
        test_result, rolled_back = post_set_key_test(store, context, name, previous)
        lines = [
            f"Credencial {name} {'actualizada' if previous is not None else 'guardada'}: {info.hint}",
            f"- Almacenamiento: {key_backend_label(store)}",
        ]
        if info.env_override_active:
            lines.append(f"- Atencion: la variable de entorno {name} esta definida y tiene prioridad sobre el store.")
        if test_result is not None:
            lines.append(f"- Test de conexion: {test_result.render()}")
            if rolled_back:
                lines.append(
                    "- La credencial fue rechazada por el endpoint y se revirtio al valor anterior."
                    if previous is not None
                    else "- La credencial fue rechazada por el endpoint y se elimino del store."
                )
            elif getattr(test_result, "error_code", "") == "auth_rejected":
                lines.append(
                    f"- Atencion: la credencial fue rechazada pero no se pudo revertir; sigue guardada. "
                    f"Borrala con /keys delete {name}."
                )
        else:
            lines.append(
                "- Test de conexion: omitido (privacy_strict activo: sin egreso externo)."
                if _context_privacy_strict(context)
                else "- Test de conexion: omitido (ningun perfil cloud usa este nombre). Usa /keys test."
            )
        return CommandResult(
            handled=True,
            user_message="\n".join(lines),
            memory_note=f"Se actualizo la credencial {name} via /keys (valor enmascarado).",
        )

    if action in {"delete", "remove", "rm"}:
        if len(parts) < 3:
            return CommandResult(handled=True, user_message=keys_usage())
        name = parts[2].strip()
        try:
            deleted = store.delete(name)
        except creds.CredentialBackendError as exc:
            return CommandResult(
                handled=True,
                user_message=(
                    f"No se pudo eliminar la credencial {name}: {exc}. "
                    "Sigue guardada; reintenta o borrala desde el gestor de credenciales del sistema."
                ),
            )
        if deleted:
            return CommandResult(
                handled=True,
                user_message=f"Credencial {name} eliminada del store seguro.",
                memory_note=f"Se elimino la credencial {name} via /keys.",
            )
        return CommandResult(handled=True, user_message=f"No existe la credencial {name} en el store.")

    if action == "test":
        if len(parts) < 3:
            return CommandResult(handled=True, user_message=keys_usage())
        if _context_privacy_strict(context):
            return CommandResult(
                handled=True,
                user_message="Test de conexion bloqueado por privacy_strict (sin egreso externo).",
            )
        name = parts[2].strip()
        base_url = parts[3] if len(parts) > 3 else key_base_url_for(context, name)
        api_key = creds.resolve_api_key(name, store=store)
        if not api_key:
            return CommandResult(
                handled=True,
                user_message=f"No hay credencial disponible para {name} (ni entorno ni store). Usa /keys set primero.",
            )
        if not base_url:
            return CommandResult(
                handled=True,
                user_message=f"Ningun perfil cloud usa {name} y no se indico base_url. Usa /keys test <NOMBRE> <base_url>.",
            )
        result = creds.test_connection(base_url=base_url, api_key=api_key)
        return CommandResult(
            handled=True,
            user_message=f"Test de conexion para {name}: {result.render()}",
            memory_note=f"Se probo la conexion de la credencial {name}: {'OK' if result.ok else 'fallo'}.",
        )

    return CommandResult(handled=True, user_message=keys_usage())


def render_keys_list(store: Any, context: CommandContext) -> str:
    infos = store.describe()
    lines = [
        "Credenciales cloud",
        f"- Almacenamiento: {key_backend_label(store)}",
        f"- Archivo: {store.file_path}",
    ]
    env_only = [
        variable
        for variable in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")
        if os.getenv(variable, "").strip() and not any(info.name == variable for info in infos)
    ]
    if not infos and not env_only:
        lines.append("- Sin credenciales registradas. Usa /keys set <NOMBRE>.")
    for info in infos:
        source = "entorno (prioridad)" if info.env_override_active else f"store ({info.storage})"
        referenced = key_profiles_for(context, info.name)
        usage = f" | perfiles: {', '.join(referenced)}" if referenced else ""
        lines.append(f"- {info.name}: {info.hint} | origen: {source} | actualizada: {info.updated_at}{usage}")
    for variable in env_only:
        lines.append(f"- {variable}: definida solo en variables de entorno")
    lines.append("Comandos: /keys set <NOMBRE> | /keys test <NOMBRE> | /keys delete <NOMBRE>")
    return "\n".join(lines)


def key_backend_label(store: Any) -> str:
    if store.backend_name == "keyring":
        return "keyring (almacen de claves del sistema: Secret Service/Keychain)"
    if store.backend_is_secure:
        return f"{store.backend_name} (cifrado por usuario del sistema)"
    return (
        f"{store.backend_name} (fallback con permisos restringidos; "
        "base64 no es cifrado; se recomienda usar variables de entorno en este sistema)"
    )


def prompt_key_secret(name: str) -> str:
    import sys

    if not sys.stdin.isatty():
        return ""
    import getpass

    try:
        return getpass.getpass(f"Valor para {name} (entrada oculta): ").strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def key_profiles_for(context: CommandContext, name: str) -> list[str]:
    registry = context.model_registry
    iter_profiles = getattr(registry, "iter_profiles", None)
    if not callable(iter_profiles):
        return []
    profiles = iter_profiles()
    if not isinstance(profiles, Iterable):
        return []
    return [profile.alias or profile.provider for profile in profiles if getattr(profile, "api_key_env", "") == name]


def key_base_url_for(context: CommandContext, name: str) -> str:
    registry = context.model_registry
    iter_profiles = getattr(registry, "iter_profiles", None)
    if not callable(iter_profiles):
        return ""
    profiles = iter_profiles()
    if not isinstance(profiles, Iterable):
        return ""
    for profile in profiles:
        if getattr(profile, "api_key_env", "") == name and getattr(profile, "base_url", ""):
            return str(profile.base_url)
    return ""


def _context_privacy_strict(context: CommandContext) -> bool:
    from nexo.egress_policy import is_privacy_strict

    settings = getattr(context, "settings", None)
    privacy_mode = getattr(settings, "model_privacy_mode", None)
    if isinstance(privacy_mode, str) and privacy_mode.strip() and is_privacy_strict(privacy_mode=privacy_mode):
        return True
    return is_privacy_strict()


def post_set_key_test(store: Any, context: CommandContext, name: str, previous: str | None) -> tuple[Any | None, bool]:
    """Run the connection test after storing. Roll back on explicit rejection."""
    from nexo import credentials as creds

    if _context_privacy_strict(context):
        return None, False
    base_url = key_base_url_for(context, name)
    if not base_url:
        return None, False
    result = creds.test_connection(base_url=base_url, api_key=store.get(name))
    rolled_back = False
    if not result.ok and result.error_code == "auth_rejected":
        try:
            if previous:
                store.set(name, previous)
            else:
                store.delete(name)
            rolled_back = True
        except (ValueError, creds.CredentialBackendError):
            try:
                store.delete(name)
                rolled_back = True
            except creds.CredentialBackendError:
                rolled_back = False  # la clave rechazada sigue guardada; el caller lo informa
    return result, rolled_back


def keys_usage() -> str:
    return (
        "Uso de /keys:\n"
        "- /keys                Lista credenciales (enmascaradas)\n"
        "- /keys set <NOMBRE>   Guarda o edita una credencial (entrada oculta)\n"
        "- /keys set <NOMBRE> <valor>\n"
        "- /keys test <NOMBRE> [base_url]\n"
        "- /keys delete <NOMBRE>\n"
        "Los valores nunca se muestran ni se registran en logs."
    )
