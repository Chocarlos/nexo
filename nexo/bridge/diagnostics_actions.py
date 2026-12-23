"""Explicit human maintenance actions; scoped, expiring, one-use approvals."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

import nexo
import nexo.bridge.managed_runtime_updates as updates
from nexo.bridge.handlers import RequestContext
from nexo.http_handlers.http_action_grants import HttpActionGrantStore, http_action_digest
from nexo.licensing import CLEAR_LICENSE_TOKEN, default_license_service
from nexo.updater import ReleaseUpdater

OPERATIONS = frozenset(
    {"license.import", "license.clear", "update.list", "update.check", "update.apply", "update.rollback"}
)
_GRANTS = HttpActionGrantStore()
_LOCK = threading.RLock()


def _fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "absent"


def perform(context: RequestContext, request: dict[str, Any]) -> dict[str, Any]:
    if set(request) - {
        "type",
        "id",
        "conversation_id",
        "operation",
        "license",
        "package_id",
        "version",
        "approval_id",
        "confirmation_token",
    }:
        raise ValueError("invalid_maintenance_fields")
    operation = request.get("operation")
    if operation not in OPERATIONS:
        raise ValueError("invalid_maintenance_operation")
    parameters = {
        "license.import": {"license"},
        "update.check": {"package_id"},
        "update.apply": {"package_id"},
        "update.rollback": {"version"},
    }.get(operation, set())
    if set(request) & ({"license", "package_id", "version"} - parameters):
        raise ValueError("invalid_maintenance_arguments")
    session = context.session()
    # Hold the session lock across checking/redeeming/executing: no new turn or
    # binding switch can race the exact operation that the human reviewed.
    with _LOCK, session._lock:
        if session.is_busy():
            raise ValueError("maintenance_requires_idle")
        scope = context.scope()
        profile = session.engine.project_context.profile
        data_dir, project_root = Path(profile.data_dir), Path(profile.root_path)
        result: dict[str, Any] = {
            "operation": operation,
            "status": "ok",
            "reason": None,
            "approval_id": None,
            "confirmation_token": None,
            "expires_at": None,
            "update": None,
            "packages": [],
            "rollback_versions": [],
            "apply_available": False,
            "inbox": None,
        }
        args: list[object] = [scope.to_dict(), session._turn_seq, operation]
        updater: ReleaseUpdater | None = None
        manifest_hash = ""
        service = default_license_service()
        if operation.startswith("license."):
            raw = request.get("license", "")
            if operation == "license.import":
                if not isinstance(raw, str) or not raw.strip() or len(raw.encode("utf-8")) > 64 * 1024:
                    raise ValueError("invalid_license_document")
                document = json.loads(raw)
                if not isinstance(document, dict):
                    raise ValueError("invalid_license_document")
            args.extend(
                (
                    str(service.store.license_path.resolve()),
                    _fingerprint(service.store.license_path),
                    hashlib.sha256(raw.encode()).hexdigest(),
                )
            )
        else:
            updater, reason = updates.installation(data_dir, project_root)
            result.update(reason=reason, apply_available=updater is not None, inbox=str(updates.inbox(data_dir)))
            verifier = updater or ReleaseUpdater(
                data_dir / "update-verification-only", current_version=nexo.__version__
            )
            if operation == "update.list":
                result["packages"] = updates.list_packages(data_dir, verifier)
                result["rollback_versions"] = updates.rollback_versions(updater) if updater else []
                return result
            if operation in {"update.check", "update.apply"}:
                checked, manifest_hash = updates.inspect_package(data_dir, request.get("package_id"), verifier)
                result["update"] = checked
                args.extend((request.get("package_id"), checked, manifest_hash))
                if operation == "update.check":
                    result["status"] = "verified"
                    return result
            if updater is None:
                result["status"] = "unavailable"
                return result
            args.extend(
                (
                    str(updater.install_root),
                    _fingerprint(updater.install_root / updates.MARKER),
                    _fingerprint(updater.rollback_manifest),
                )
            )
            if operation == "update.rollback":
                version = request.get("version")
                if not isinstance(version, str) or version not in updates.rollback_versions(updater):
                    raise ValueError("rollback_not_available")
                args.append(version)
        token = {
            "license.clear": CLEAR_LICENSE_TOKEN,
            "license.import": "IMPORT-LICENSE",
            "update.apply": "APPLY-RUNTIME-UPDATE",
            "update.rollback": "ROLLBACK-RUNTIME-UPDATE",
        }[operation]
        digest = http_action_digest(action_kind=operation, argv=(json.dumps(args, sort_keys=True, default=str),))
        approval_id = request.get("approval_id")
        if approval_id is None:
            grant = _GRANTS.issue(action_kind=operation, action_digest=digest)
            return {
                **result,
                "status": "approval_required",
                "approval_id": grant["grant_id"],
                "confirmation_token": token,
                "expires_at": grant["expires_at"],
            }
        if not isinstance(approval_id, str) or request.get("confirmation_token") != token:
            raise ValueError("maintenance_confirmation_incorrect")
        redeemed, _ = _GRANTS.redeem(grant_id=approval_id, action_kind=operation, action_digest=digest)
        if not redeemed:
            raise ValueError("maintenance_approval_invalid")
        if operation == "license.import":
            service.import_license_text(request["license"])
        elif operation == "license.clear":
            service.clear_license(CLEAR_LICENSE_TOKEN)
        elif operation == "update.apply" and updater is not None:
            updates.apply_package(data_dir, request["package_id"], updater, result["update"], manifest_hash)
        elif operation == "update.rollback" and updater is not None:
            updater.rollback(request["version"])
        result["status"] = {
            "license.import": "imported",
            "license.clear": "cleared",
            "update.apply": "applied",
            "update.rollback": "rolled_back",
        }[operation]
        return result
