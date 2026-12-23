"""Public command handlers for declarative Skills and optional extras."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _result(result_type: type[Any], **values: object) -> Any:
    return result_type(**values)


def handle_skills_command(user_input: str, context: Any, result_type: type[Any]) -> Any:
    from nexo.skills import SkillInstaller, SkillStateStore, discover_skill_catalog, load_skill

    root = getattr(getattr(context, "project_context", None), "root_path", None) or Path.cwd()
    parts = user_input.split()
    action = parts[1].lower() if len(parts) > 1 else "list"
    catalog = discover_skill_catalog(Path(root))
    entries = list(catalog.get("entries", []) or [])
    if action == "install":
        if len(parts) < 3:
            return _result(result_type, handled=True, user_message="Indica la ruta del ZIP o directorio de la Skill.")
        try:
            installed = SkillInstaller(Path(root)).install(Path(parts[2]))
        except (FileExistsError, KeyError, OSError, ValueError) as exc:
            return _result(result_type, handled=True, user_message=f"No pude instalar la Skill: {exc}")
        return _result(
            result_type,
            handled=True,
            user_message=f"Skill instalada y verificada: {installed.get('id')} ({installed.get('digest_sha256')}).",
        )
    if action == "remove":
        if len(parts) < 3:
            return _result(result_type, handled=True, user_message="Indica el id de la Skill de workspace.")
        try:
            SkillInstaller(Path(root)).remove(parts[2])
        except (KeyError, OSError, ValueError) as exc:
            return _result(result_type, handled=True, user_message=f"No pude eliminar la Skill: {exc}")
        return _result(result_type, handled=True, user_message=f"Skill de workspace eliminada: {parts[2]}.")
    if action in {"enable", "disable"}:
        if len(parts) < 3:
            return _result(result_type, handled=True, user_message="Indica el id de la Skill.")
        skill_id = parts[2]
        try:
            record = load_skill(Path(root), skill_id)
            if record.status != "available":
                raise ValueError("la Skill no es compatible con este entorno")
            SkillStateStore(Path(root)).set_enabled(skill_id, action == "enable")
        except (KeyError, OSError, ValueError) as exc:
            return _result(result_type, handled=True, user_message=f"No pude cambiar la Skill: {exc}")
        state = "habilitada" if action == "enable" else "deshabilitada"
        return _result(result_type, handled=True, user_message=f"Skill {skill_id} {state}.")
    if action == "info" and len(parts) > 2:
        try:
            record = load_skill(Path(root), parts[2])
        except (KeyError, OSError, ValueError) as exc:
            return _result(result_type, handled=True, user_message=f"Skill no disponible: {exc}")
        return _result(
            result_type,
            handled=True,
            user_message=(
                f"{record.manifest.name} ({record.manifest.skill_id}) {record.manifest.version}\n"
                f"- origen: {record.source}\n"
                f"- tools: {', '.join(record.manifest.tools) or 'ninguna'}\n"
                f"- modos: {', '.join(record.manifest.allowed_modes)}\n"
                f"- digest: {record.digest_sha256}\n"
                f"- instrucciones: {len(record.instructions_text)} caracteres"
            ),
            memory_note=f"Se consulto la Skill {record.manifest.skill_id}.",
        )
    if action == "verify" and len(parts) > 2:
        try:
            record = load_skill(Path(root), parts[2])
        except (KeyError, OSError, ValueError) as exc:
            return _result(result_type, handled=True, user_message=f"Verificacion fallida: {exc}")
        return _result(
            result_type,
            handled=True,
            user_message=f"Skill verificada: {record.manifest.skill_id} {record.manifest.version} ({record.digest_sha256})",
        )
    if action not in {"list", "info", "verify"}:
        return _result(
            result_type,
            handled=True,
            user_message="Accion de Skills invalida. Usa list, info, verify, enable, disable, install o remove.",
        )
    lines = [
        "Skills disponibles",
        f"- total={len(entries)} disponibles={sum(1 for entry in entries if entry.get('status') == 'available')}",
    ]
    state_store = SkillStateStore(Path(root))
    for entry in entries[:40]:
        entry_id = str(entry.get("id", ""))
        enabled = state_store.enabled(entry_id, source=str(entry.get("source", ""))) if entry_id else False
        lines.append(
            f"- {entry.get('id', 'unknown')} {entry.get('version', '')} "
            f"[{entry.get('status', 'unknown')}; {'enabled' if enabled else 'disabled'}] "
            f"{entry.get('description', '')}"
        )
        if entry.get("reason"):
            lines.append(f"  razon: {entry['reason']}")
    return _result(
        result_type,
        handled=True,
        user_message="\n".join(lines),
        memory_note="Se consulto el catalogo local de Skills.",
    )


def handle_extras_command(user_input: str, context: Any, result_type: type[Any]) -> Any:
    from nexo.extras import EXTRA_CATALOG, ExtraManager, catalog_entry

    root = getattr(getattr(context, "project_context", None), "root_path", None) or Path.cwd()
    parts = user_input.split()
    action = parts[1].lower() if len(parts) > 1 else "list"
    manager = ExtraManager(Path(root))
    if action == "install":
        if len(parts) < 3:
            return _result(result_type, handled=True, user_message="Indica la ruta del ZIP del extra.")
        entry = catalog_entry(parts[2])
        if entry is not None:
            return _result(
                result_type,
                handled=True,
                user_message=(
                    f"El catalogo no tiene un ZIP descargable para {entry.extra_id}. "
                    f"Instala el bundle verificado con: {entry.installation}"
                ),
            )
        try:
            record = manager.install(Path(parts[2]))
        except (FileExistsError, OSError, ValueError) as exc:
            return _result(result_type, handled=True, user_message=f"No pude instalar el extra: {exc}")
        return _result(
            result_type,
            handled=True,
            user_message=f"Extra instalado y verificado: {record.manifest.extra_id} ({record.archive_sha256}).",
        )
    if action == "verify" and len(parts) > 2:
        try:
            record = manager.verify(parts[2])
        except (KeyError, OSError, ValueError) as exc:
            return _result(result_type, handled=True, user_message=f"Verificacion de extra fallida: {exc}")
        return _result(
            result_type,
            handled=True,
            user_message=f"Extra verificado: {record.manifest.extra_id} {record.manifest.version} ({record.tree_sha256})",
        )
    if action in {"remove", "rollback"} and len(parts) > 2:
        try:
            if action == "rollback":
                manager.rollback(parts[2])
            else:
                manager.remove(parts[2])
        except (KeyError, OSError, ValueError) as exc:
            return _result(
                result_type,
                handled=True,
                user_message=f"No pude {'revertir' if action == 'rollback' else 'eliminar'} el extra: {exc}",
            )
        return _result(
            result_type,
            handled=True,
            user_message=f"Extra {'revertido' if action == 'rollback' else 'eliminado'}: {parts[2]}.",
        )
    if action not in {"list", "install", "verify", "remove", "rollback"} or (action != "list" and len(parts) < 3):
        return _result(
            result_type,
            handled=True,
            user_message="Accion de extras invalida. Usa list, install, verify, remove o rollback.",
        )
    records = manager.list_installed()
    lines = ["Catalogo de extras", f"- disponibles={len(EXTRA_CATALOG)} instalados={len(records)}"]
    installed_ids = {record.manifest.extra_id: record for record in records}
    for entry in EXTRA_CATALOG:
        record = installed_ids.get(entry.extra_id)
        status = record.status if record else "no instalado"
        lines.append(
            f"- {entry.extra_id} [{status}] {entry.name}; {entry.approximate_size}; "
            f"plataformas={','.join(entry.platforms)}"
        )
        lines.append(f"  {entry.description} Instalacion: {entry.installation}")
    lines.append("Extras instalados")
    for record in records:
        lines.append(
            f"- {record.manifest.extra_id} {record.manifest.version} "
            f"[{record.status}; {record.manifest.kind}] {record.manifest.description}"
        )
    if not records:
        lines.append("- Ningun extra instalado.")
    return _result(
        result_type, handled=True, user_message="\n".join(lines), memory_note="Se consultaron los extras locales."
    )
