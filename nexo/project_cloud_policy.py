from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from nexo.conversation_paths import is_link_or_reparse_point
from nexo.conversation_scope import ConversationScope
from nexo.storage import harden_directory, write_private_text

PROJECT_CLOUD_POLICY_SCHEMA = "nexo.project_cloud_policy"
PROJECT_CLOUD_POLICY_VERSION = 1
CURRENT_CLOUD_CONSENT_VERSION = "2026-07-17.v1"
_PROJECT_ID_RE = re.compile(r"^[a-f0-9]{24}$")
_POLICY_FIELDS = frozenset(
    {
        "schema",
        "schema_version",
        "project_id",
        "enabled",
        "consent_version",
        "accepted_at",
        "updated_at",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _validate_timestamp(value: object, *, nullable: bool = False) -> str | None:
    if nullable and value is None:
        return None
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("Timestamp de politica cloud invalido")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError("Timestamp de politica cloud invalido") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError("Timestamp de politica cloud debe usar UTC")
    return parsed.isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class ProjectCloudPolicy:
    project_id: str | None
    available: bool
    enabled: bool = False
    consent_version: str | None = None
    accepted_at: str | None = None
    updated_at: str | None = None
    requires_reconsent: bool = False
    reason: str = ""
    # False: el proyecto no guardo politica y hereda la configuracion global.
    configured: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "project_id": self.project_id,
            "available": self.available,
            "enabled": self.enabled,
            "consent_version": self.consent_version,
            "current_consent_version": CURRENT_CLOUD_CONSENT_VERSION,
            "accepted_at": self.accepted_at,
            "updated_at": self.updated_at,
            "requires_reconsent": self.requires_reconsent,
            "reason": self.reason or None,
            "configured": self.configured,
            "inherits_global": not self.configured,
        }


class ProjectCloudPolicyStore:
    """Autoridad durable de egress cloud por proyecto; siempre falla cerrado."""

    def __init__(self, data_root: Path) -> None:
        self.data_root = Path(data_root).expanduser().resolve()
        self.projects_root = self.data_root / "projects"
        if self.projects_root.exists() and is_link_or_reparse_point(self.projects_root):
            raise ValueError("El root privado de proyectos no es seguro")
        self.projects_root.mkdir(parents=True, exist_ok=True)
        if is_link_or_reparse_point(self.projects_root):
            raise ValueError("El root privado de proyectos no es seguro")
        harden_directory(self.data_root)
        harden_directory(self.projects_root)
        self._canonical_root = self.projects_root.resolve(strict=True)
        self._lock = threading.RLock()

    def load(self, scope: ConversationScope) -> ProjectCloudPolicy:
        project_id = self._project_id(scope, required=False)
        if project_id is None:
            return ProjectCloudPolicy(
                project_id=None,
                available=False,
                reason="Abre una carpeta como proyecto para habilitar modelos cloud.",
            )
        target = self._policy_file(project_id)
        with self._lock:
            self._assert_private_root()
            if not target.exists():
                return ProjectCloudPolicy(project_id=project_id, available=True)
            self._validate_project_dir(project_id)
            if is_link_or_reparse_point(target):
                raise ValueError("cloud-policy.json no puede ser un enlace")
            try:
                payload = json.loads(target.read_text(encoding="utf-8", errors="strict"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ValueError("Politica cloud persistida invalida") from exc
            return self._from_payload(project_id, payload)

    def set(
        self,
        scope: ConversationScope,
        *,
        enabled: bool,
        consent_version: str,
    ) -> ProjectCloudPolicy:
        if type(enabled) is not bool:
            raise TypeError("enabled debe ser booleano")
        project_id = self._project_id(scope, required=True)
        assert project_id is not None
        if consent_version != CURRENT_CLOUD_CONSENT_VERSION:
            raise ValueError("La version de consentimiento cloud no es la vigente")
        with self._lock:
            self._assert_private_root()
            project_dir = self.projects_root / project_id
            if project_dir.exists() and is_link_or_reparse_point(project_dir):
                raise ValueError("El directorio privado del proyecto no es seguro")
            project_dir.mkdir(parents=False, exist_ok=True)
            self._validate_project_dir(project_id)
            harden_directory(project_dir)
            target = self._policy_file(project_id)
            if target.exists() and is_link_or_reparse_point(target):
                raise ValueError("cloud-policy.json no puede ser un enlace")
            now = _utc_now()
            previous = self.load(scope)
            accepted_at = now if enabled else previous.accepted_at
            payload = {
                "schema": PROJECT_CLOUD_POLICY_SCHEMA,
                "schema_version": PROJECT_CLOUD_POLICY_VERSION,
                "project_id": project_id,
                "enabled": enabled,
                "consent_version": consent_version,
                "accepted_at": accepted_at,
                "updated_at": now,
            }
            write_private_text(
                target,
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                retries=3,
            )
            return self._from_payload(project_id, payload)

    def _from_payload(self, project_id: str, payload: object) -> ProjectCloudPolicy:
        if not isinstance(payload, dict) or set(payload) != _POLICY_FIELDS:
            raise ValueError("Politica cloud persistida contiene campos invalidos")
        if payload.get("schema") != PROJECT_CLOUD_POLICY_SCHEMA:
            raise ValueError("Schema de politica cloud invalido")
        if type(payload.get("schema_version")) is not int or payload["schema_version"] != PROJECT_CLOUD_POLICY_VERSION:
            raise ValueError("Version de politica cloud invalida")
        if payload.get("project_id") != project_id:
            raise ValueError("La politica cloud no pertenece al proyecto")
        enabled = payload.get("enabled")
        if type(enabled) is not bool:
            raise ValueError("enabled persistido debe ser booleano")
        consent_version = payload.get("consent_version")
        if not isinstance(consent_version, str) or not consent_version.strip():
            raise ValueError("consent_version persistido es invalido")
        accepted_at = _validate_timestamp(payload.get("accepted_at"), nullable=True)
        updated_at = _validate_timestamp(payload.get("updated_at"))
        if enabled and accepted_at is None:
            raise ValueError("Una politica cloud habilitada requiere accepted_at")
        obsolete = enabled and consent_version != CURRENT_CLOUD_CONSENT_VERSION
        return ProjectCloudPolicy(
            project_id=project_id,
            available=True,
            enabled=bool(enabled and not obsolete),
            consent_version=consent_version,
            accepted_at=accepted_at,
            updated_at=updated_at,
            requires_reconsent=obsolete,
            reason="El consentimiento cloud cambio; revisa y acepta la version vigente." if obsolete else "",
            configured=True,
        )

    @staticmethod
    def supports_project_id(project_id: str | None) -> bool:
        return bool(project_id) and bool(_PROJECT_ID_RE.fullmatch(str(project_id)))

    def _project_id(self, scope: ConversationScope, *, required: bool) -> str | None:
        if not isinstance(scope, ConversationScope):
            raise TypeError("Se requiere un ConversationScope")
        project_id = str(scope.project_id or "")
        if not scope.has_project:
            if required:
                raise ValueError("Se requiere un proyecto abierto para cambiar la politica cloud")
            return None
        if not _PROJECT_ID_RE.fullmatch(project_id):
            raise ValueError("project_id no es compatible con la politica cloud")
        return project_id

    def _policy_file(self, project_id: str) -> Path:
        return self.projects_root / project_id / "cloud-policy.json"

    def _validate_project_dir(self, project_id: str) -> None:
        self._assert_private_root()
        project_dir = self.projects_root / project_id
        if not project_dir.is_dir() or is_link_or_reparse_point(project_dir):
            raise ValueError("El directorio privado del proyecto no es seguro")
        if project_dir.resolve(strict=True).parent != self._canonical_root:
            raise ValueError("El directorio privado del proyecto escapa del root")

    def _assert_private_root(self) -> None:
        if (
            not self.projects_root.is_dir()
            or is_link_or_reparse_point(self.projects_root)
            or self.projects_root.resolve(strict=True) != self._canonical_root
        ):
            raise ValueError("El root privado de proyectos no es seguro")
