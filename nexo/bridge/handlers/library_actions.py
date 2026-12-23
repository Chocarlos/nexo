"""Explicit project-local package management with bounded, one-use approvals."""

from __future__ import annotations

import atexit
import json
import tempfile
import threading
import time
import weakref
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.bridge.handlers.library_actions_packages import (
    checked_target,
    copy_archive,
    install_package,
    installed_package,
    package_state,
    preview_archive,
    validate_plugin,
)
from nexo.data_paths import workspace_data_dir
from nexo.extras import ExtraManager
from nexo.http_handlers.http_action_grants import HttpActionGrantStore, http_action_digest
from nexo.plugin_packages import MAX_PLUGIN_ARCHIVE_BYTES, PluginPackages
from nexo.redaction import redact_sensitive_text
from nexo.skills import SkillInstaller, SkillStateStore
from nexo.workspace_locks import WorkspaceLockManager

_ACTIONS = {
    "install_extra",
    "install_skill",
    "remove_extra",
    "remove_skill",
    "install_plugin",
    "remove_plugin",
    "enable_plugin",
    "disable_plugin",
}


class _Refused(ValueError):
    """Rechazo por estado del motor/proyecto: codigo estable, sin datos del paquete."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_GRANTS = HttpActionGrantStore(ttl_seconds=300, max_grants=8)
_LOCK = threading.RLock()


@dataclass(frozen=True)
class _Pending:
    owner: weakref.ReferenceType[Any]
    root: Path
    conversation: str
    preview: str
    digest: str
    created: float
    target: Path
    state_path: Path
    state_digest: str
    extra_state: tuple[Path, ...]
    temporary: tempfile.TemporaryDirectory[str] | None = None

    def cleanup(self) -> None:
        if self.temporary is not None:
            self.temporary.cleanup()


_PENDING: dict[str, _Pending] = {}


def _prune(*, all_pending: bool = False) -> None:
    with _LOCK:
        for key, pending in tuple(_PENDING.items()):
            if all_pending or pending.owner() is None or time.monotonic() - pending.created > 300:
                _PENDING.pop(key).cleanup()


atexit.register(_prune, all_pending=True)


def _root(context: RequestContext) -> Path:
    session = context.session()
    root = Path(session.engine.project_context.profile.root_path).resolve()
    primary = context.scope().primary_working_directory
    if primary is None or Path(primary).resolve() != root or not root.is_dir():
        raise _Refused("project_not_open")
    if session.is_busy():
        raise _Refused("engine_busy")
    return root


def _clean_preview(preview: dict[str, Any]) -> dict[str, Any]:
    result = dict(preview)
    for key in ("name", "version", "trust_level"):
        if key != "name" and (
            len(str(result[key])) > 160 or redact_sensitive_text(str(result[key]), 160) != str(result[key])
        ):
            raise ValueError("Metadatos fuera del limite revisable")
        result[key] = redact_sensitive_text(str(result[key]), 160)
    if len(result["tools"]) > 512 or any(len(str(t)) > 128 for t in result["tools"]):
        raise ValueError("Permisos fuera del limite revisable")
    result["tools"] = [str(t) for t in result["tools"]]
    if "tags" in result:
        result["tags"] = [redact_sensitive_text(str(tag), 80) for tag in result["tags"][:30]]
    return result


def _prepare(context: RequestContext, request: Mapping[str, Any]) -> dict[str, Any]:
    action = request.get("action")
    if action not in _ACTIONS or set(request) - {"type", "id", "conversation_id", "action", "archive_path", "item_id"}:
        raise ValueError("Solicitud de paquete invalida")
    root = _root(context)
    kind = "plugin" if str(action).endswith("plugin") else ("extra" if str(action).endswith("extra") else "skill")
    temporary = None
    archive: Path | None = None
    try:
        if str(action).startswith("install"):
            source = request.get("archive_path")
            if not isinstance(source, str) or not source or len(source) > 4096 or source.startswith(("\\\\", "//")):
                raise ValueError("Selecciona un ZIP local desde el dialogo nativo")
            if "item_id" in request:
                raise ValueError("El id procede exclusivamente del manifest")
            temporary = tempfile.TemporaryDirectory(prefix="nexo-library-preview-")
            archive = Path(temporary.name) / "package.zip"
            if kind == "plugin" and Path(source).stat().st_size > MAX_PLUGIN_ARCHIVE_BYTES:
                raise ValueError("ZIP de plugin demasiado grande")
            digest, size = copy_archive(Path(source), archive)
            preview = {**preview_archive(archive, kind), "digest_sha256": digest, "size_bytes": size}
            target, state_path = checked_target(root, kind, preview["item_id"], preview["version"])
            if target.exists():
                raise FileExistsError("El paquete ya esta instalado")
        else:
            if "archive_path" in request or not isinstance(request.get("item_id"), str):
                raise ValueError("Indica el id del paquete instalado")
            preview = installed_package(root, kind, request["item_id"])
            target, state_path = checked_target(root, kind, preview["item_id"], preview["version"])
            if target.resolve() != preview.pop("path").resolve():
                raise ValueError("Paquete fuera del directorio gestionado")
            preview.update(
                size_bytes=sum(p.stat().st_size for p in target.rglob("*") if p.is_file()),
                file_count=sum(1 for p in target.rglob("*") if p.is_file()),
            )
        if kind == "plugin" and not str(action).startswith("install"):
            preview.update(size_bytes=target.stat().st_size, file_count=1)
        preview = _clean_preview(preview)
        extra_state = (SkillStateStore(root).path,) if kind == "skill" else ()
        state_digest, files = package_state(target, state_path, extra_state)
        archive_files: list[str] = []
        if str(action).startswith("install"):
            assert archive is not None
            with zipfile.ZipFile(archive) as bundle:
                archive_files = sorted(info.filename for info in bundle.infolist() if not info.is_dir())
            files = [target.name] if kind == "plugin" else archive_files
        preview["review"] = {
            "source": "local_zip" if str(action).startswith("install") else "installed",
            "origin": str(Path(request["archive_path"]).resolve())
            if str(action).startswith("install")
            else str(target.resolve()),
            "destination": str(target.resolve()),
            "files": files,
            "archive_files": archive_files,
            "state_files": [str(path.resolve()) for path in (state_path, *extra_state)],
            "permissions": preview.pop("permissions"),
        }

        def reviewable(value: Any) -> bool:
            if isinstance(value, str):
                return len(value) <= 4096 and not any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)
            if isinstance(value, dict):
                return all(reviewable(key) and reviewable(item) for key, item in value.items())
            if isinstance(value, list):
                return all(reviewable(item) for item in value)
            return type(value) in {int, bool, float} or value is None

        if not reviewable(preview["review"]):
            raise ValueError("Plan con texto no representable")
        plan = json.dumps(preview, sort_keys=True, ensure_ascii=False)
        if len(plan.encode("utf-8")) > 256 * 1024:
            raise ValueError("Plan demasiado grande para revisar completo")
        action_digest = http_action_digest(
            action_kind="library",
            argv=[
                context.conversation_id,
                str(root),
                action,
                preview["item_id"],
                preview["version"],
                preview["digest_sha256"],
                plan,
                state_digest,
            ],
        )
        issued = _GRANTS.issue(action_kind="library", action_digest=action_digest)
        grant = str(issued["grant_id"])
        result = {
            **preview,
            "action": action,
            "status": "approval_required",
            "approval_id": grant,
            "confirmation_token": f"{action} {preview['item_id']}",
            "expires_at": issued["expires_at"],
        }
        pending = _Pending(
            weakref.ref(context.session()),
            root,
            context.conversation_id,
            json.dumps(result, sort_keys=True),
            action_digest,
            time.monotonic(),
            target,
            state_path,
            state_digest,
            extra_state,
            temporary,
        )
        _prune()
        with _LOCK:
            while len(_PENDING) >= 8:
                _PENDING.pop(next(iter(_PENDING))).cleanup()
            _PENDING[grant] = pending
        return result
    except BaseException:
        if temporary is not None:
            temporary.cleanup()
        raise


def _commit(context: RequestContext, request: Mapping[str, Any]) -> dict[str, Any]:
    if (
        set(request) - {"type", "id", "conversation_id", "approval_id", "confirmation_token", "approved"}
        or type(request.get("approved")) is not bool
    ):
        raise ValueError("Confirmacion de paquete invalida")
    _prune()
    root = _root(context)
    grant = request.get("approval_id")
    if not isinstance(grant, str):
        raise ValueError("Falta la aprobacion")
    with _LOCK:
        pending = _PENDING.get(grant)
        if (
            pending is None
            or pending.owner() is not context.session()
            or pending.root != root
            or pending.conversation != context.conversation_id
        ):
            raise ValueError("Aprobacion ausente o de otra conversacion/proyecto")
        prepared = json.loads(pending.preview)
        if request.get("confirmation_token") != prepared["confirmation_token"]:
            raise ValueError("Confirmacion estricta incorrecta")
        accepted, reason = _GRANTS.redeem(grant_id=grant, action_kind="library", action_digest=pending.digest)
        if not accepted:
            raise ValueError(f"Aprobacion invalida: {reason}")
        _PENDING.pop(grant)
    try:
        result = {**prepared, "approval_id": None, "confirmation_token": None, "expires_at": None}
        if not request["approved"]:
            return {**result, "status": "cancelled"}
        kind = (
            "plugin"
            if result["action"].endswith("plugin")
            else ("extra" if result["action"].endswith("extra") else "skill")
        )
        locks = WorkspaceLockManager.for_data_dir(workspace_data_dir(root))
        with locks.mutation_guard():
            if _root(context) != root or any(lock.mode == "write" for lock in locks.list_locks()):
                raise ValueError("Proyecto ocupado por otra operacion")
            target, state_path = checked_target(root, kind, result["item_id"], result["version"])
            if (
                target != pending.target
                or state_path != pending.state_path
                or package_state(target, state_path, pending.extra_state)[0] != pending.state_digest
            ):
                raise ValueError("El estado cambio; prepara de nuevo")
            if result["action"].startswith("install"):
                if pending.temporary is None:
                    raise ValueError("Snapshot del paquete ausente")
                install_package(root, kind, result, Path(pending.temporary.name) / "package.zip")
                return {**result, "status": "installed"}
            current = installed_package(root, kind, result["item_id"])
            checked_target(root, kind, result["item_id"], result["version"])
            if current["version"] != result["version"] or current["digest_sha256"] != result["digest_sha256"]:
                raise ValueError("El paquete cambio desde la aprobacion")
            manager = (
                PluginPackages(root)
                if kind == "plugin"
                else (ExtraManager(root) if kind == "extra" else SkillInstaller(root))
            )
            if result["action"] in {"enable_plugin", "disable_plugin"}:
                assert isinstance(manager, PluginPackages)
                enabled = result["action"] == "enable_plugin"
                manager.set_enabled(result["item_id"], enabled, result["digest_sha256"], validate_plugin)
                return {**result, "status": "enabled" if enabled else "disabled"}
            manager.remove(result["item_id"])
            return {**result, "status": "removed"}
    finally:
        pending.cleanup()


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            result = (
                _prepare(context, request)
                if context.request_type == "library.action.prepare"
                else _commit(context, request)
            )
            context.emit(
                {
                    "type": "library.action.result",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "result": result,
                }
            )
        except Exception as exc:  # noqa: BLE001 - untrusted package metadata never enters errors
            context.emit(
                events.error(
                    f"{context.request_type}: {exc.code if isinstance(exc, _Refused) else type(exc).__name__}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.LIBRARY_ACTION_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return (
        {"library_actions": 1, "plugin_management": 1}
        if all(registry.get(name) is handle for name in handlers())
        else {}
    )
