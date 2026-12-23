from __future__ import annotations

import base64
import hashlib
import importlib
import importlib.resources
import json
import os
import secrets
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

LICENSE_SCHEMA = "nexo.license"
LICENSE_VERSION = "1.0"
CLEAR_LICENSE_TOKEN = "CONFIRM-CLEAR-LICENSE"
LICENSE_FILE_ENV = "NEXO_LICENSE_FILE"
LICENSE_PUBLIC_KEYS_ENV = "NEXO_LICENSE_PUBLIC_KEYS"
LICENSE_PUBLIC_KEYS_FILE_ENV = "NEXO_LICENSE_PUBLIC_KEYS_FILE"
LICENSE_PUBLIC_KEY_ENV = "NEXO_LICENSE_PUBLIC_KEY"
LICENSE_KEY_ID_ENV = "NEXO_LICENSE_KEY_ID"
LICENSE_ENFORCEMENT_ENV = "NEXO_LICENSE_ENFORCEMENT"
PACKAGED_PUBLIC_KEYS_FILE = "license_public_keys.json"

_KNOWN_EDITIONS = {"free", "personal", "professional", "enterprise"}
KNOWN_LICENSE_TYPES = frozenset({"license", "subscription", "trial", "free"})
_BASE_FEATURES: dict[str, bool] = {
    "cli": True,
    "local_http": True,
    "local_app_basic": True,
    "local_app_full": False,
    "local_models": True,
    "cloud_profiles": False,
    "persistent_missions_basic": True,
    "persistent_missions_extended": False,
    "advanced_reports": False,
    "commercial_use": False,
    "enterprise_offline_activation": False,
    "priority_support": False,
}
_FEATURE_UPGRADES: dict[str, dict[str, bool]] = {
    "free": {},
    "personal": {
        "local_app_full": True,
        "cloud_profiles": True,
        "persistent_missions_extended": True,
    },
    "professional": {
        "local_app_full": True,
        "cloud_profiles": True,
        "persistent_missions_extended": True,
        "advanced_reports": True,
        "commercial_use": True,
    },
    "enterprise": {
        "local_app_full": True,
        "cloud_profiles": True,
        "persistent_missions_extended": True,
        "advanced_reports": True,
        "commercial_use": True,
        "enterprise_offline_activation": True,
        "priority_support": True,
    },
}
_EDITION_LIMITS: dict[str, dict[str, int]] = {
    "free": {
        "max_active_repositories": 1,
        "max_parallel_missions": 1,
        "max_persistent_jobs": 3,
        "max_report_exports": 1,
        "allowed_users": 1,
        "allowed_machines": 1,
    },
    "personal": {
        "max_active_repositories": 3,
        "max_parallel_missions": 2,
        "max_persistent_jobs": 20,
        "max_report_exports": 20,
        "allowed_users": 1,
        "allowed_machines": 2,
    },
    "professional": {
        "max_active_repositories": 20,
        "max_parallel_missions": 4,
        "max_persistent_jobs": 100,
        "max_report_exports": 200,
        "allowed_users": 1,
        "allowed_machines": 3,
    },
    "enterprise": {
        "max_active_repositories": -1,
        "max_parallel_missions": -1,
        "max_persistent_jobs": -1,
        "max_report_exports": -1,
        "allowed_users": -1,
        "allowed_machines": -1,
    },
}
LICENSE_LIMIT_IGNORED_JOB_STATUSES = frozenset({"blocked", "completed", "failed", "cancelled"})


@dataclass(frozen=True)
class Entitlements:
    edition: str
    features: dict[str, bool] = field(default_factory=dict)
    limits: dict[str, int] = field(default_factory=dict)
    source: str = "default"

    def to_dict(self) -> dict[str, object]:
        return {
            "edition": self.edition,
            "features": dict(self.features),
            "limits": dict(self.limits),
            "source": self.source,
        }


@dataclass(frozen=True)
class LicenseSnapshot:
    edition: str
    effective_edition: str
    status: str
    source: str
    entitlements: Entitlements
    license_type: str = "free"
    license_id: str | None = None
    customer_id: str | None = None
    issued_at: str | None = None
    not_before: str | None = None
    expires_at: str | None = None
    offline_grace_days: int = 0
    local_first: bool = True
    degraded_to_free: bool = False
    verification: dict[str, object] = field(default_factory=dict)
    messages: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "edition": self.edition,
            "effective_edition": self.effective_edition,
            "status": self.status,
            "source": self.source,
            "license_type": self.license_type,
            "license_id": self.license_id,
            "customer_id": self.customer_id,
            "issued_at": self.issued_at,
            "not_before": self.not_before,
            "expires_at": self.expires_at,
            "offline_grace_days": self.offline_grace_days,
            "local_first": self.local_first,
            "degraded_to_free": self.degraded_to_free,
            "enforcement": {"mode": license_enforcement_mode(), "env": LICENSE_ENFORCEMENT_ENV},
            "verification": dict(self.verification),
            "entitlements": self.entitlements.to_dict(),
            "messages": list(self.messages),
        }


def default_license_path() -> Path:
    configured = os.environ.get(LICENSE_FILE_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "Nexo" / "license.json"
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "nexo" / "license.json"


def entitlements_for_edition(
    edition: str,
    *,
    feature_overrides: dict[str, object] | None = None,
    limit_overrides: dict[str, object] | None = None,
    source: str = "default",
) -> Entitlements:
    normalized = _normalize_edition(edition)
    features = dict(_BASE_FEATURES)
    features.update(_FEATURE_UPGRADES[normalized])
    for key, value in (feature_overrides or {}).items():
        if key in _BASE_FEATURES and isinstance(value, bool):
            features[str(key)] = value
    limits = dict(_EDITION_LIMITS[normalized])
    for key, value in (limit_overrides or {}).items():
        coerced = _coerce_int(value)
        if coerced is not None:
            limits[str(key)] = coerced
    return Entitlements(edition=normalized, features=features, limits=limits, source=source)


class LicenseStore:
    def __init__(self, license_path: Path | None = None) -> None:
        self.license_path = Path(license_path) if license_path is not None else default_license_path()
        self.installation_path = self.license_path.with_name("installation.json")

    def read_text(self) -> str | None:
        try:
            return self.license_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def save_document(self, document: dict[str, object]) -> None:
        self.license_path.parent.mkdir(parents=True, exist_ok=True)
        rendered = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
        tmp_path = self.license_path.with_suffix(self.license_path.suffix + ".tmp")
        tmp_path.write_text(rendered + "\n", encoding="utf-8")
        tmp_path.replace(self.license_path)

    def delete(self) -> bool:
        try:
            self.license_path.unlink()
            return True
        except FileNotFoundError:
            return False

    def installation_id(self) -> str:
        try:
            raw = json.loads(self.installation_path.read_text(encoding="utf-8"))
            value = raw.get("installation_id") if isinstance(raw, dict) else None
            if isinstance(value, str) and value.strip():
                return value.strip()
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass
        installation_id = secrets.token_urlsafe(32)
        self.installation_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"installation_id": installation_id, "schema": "nexo.installation", "version": 1}
        tmp_path = self.installation_path.with_suffix(self.installation_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp_path.replace(self.installation_path)
        return installation_id

    def installation_fingerprint(self) -> str:
        return _installation_hash(self.installation_id())


class LicenseVerifier:
    def __init__(self, public_keys: dict[str, bytes] | None = None) -> None:
        self._public_keys = public_keys

    def verify(
        self,
        document: dict[str, object],
        *,
        installation_id_provider: Callable[[], str] | None = None,
    ) -> tuple[dict[str, object], dict[str, object]]:
        payload = _validate_document_shape(document)
        key_id = str(document["key_id"])
        signature = _decode_base64url(str(document["signature"]))
        public_keys = self._public_keys if self._public_keys is not None else _public_keys_from_env()
        public_key = public_keys.get(key_id)
        if public_key is None:
            raise ValueError(f"llave publica de licencia no configurada para key_id={key_id}")
        try:
            ed25519_module = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
        except ImportError as exc:  # pragma: no cover - depends on optional environment
            raise ValueError("verificador Ed25519 no disponible; instala el extra [license]") from exc
        Ed25519PublicKey = vars(ed25519_module)["Ed25519PublicKey"]
        try:
            Ed25519PublicKey.from_public_bytes(public_key).verify(signature, _canonical_payload(payload))
        except Exception as exc:
            raise ValueError("firma de licencia invalida") from exc
        bound = _binding_value(payload)
        if bound:
            if installation_id_provider is None:
                raise ValueError("licencia ligada a instalacion, pero no hay installation_id local")
            current = _installation_hash(installation_id_provider())
            if not secrets.compare_digest(bound, current):
                raise ValueError("licencia ligada a otra instalacion local")
        return payload, {
            "algorithm": "ed25519",
            "key_id": key_id,
            "signature": "valid",
            "bound_to_installation": bool(bound),
        }


class LicenseService:
    def __init__(
        self,
        *,
        store: LicenseStore | None = None,
        verifier: LicenseVerifier | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store or LicenseStore()
        self.verifier = verifier or LicenseVerifier()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def status(self) -> LicenseSnapshot:
        raw = self.store.read_text()
        if not raw:
            return free_snapshot(source="default_free")
        try:
            document = json.loads(raw)
            if not isinstance(document, dict):
                raise ValueError("licencia debe ser un objeto JSON")
            payload, verification = self.verifier.verify(document, installation_id_provider=self.store.installation_id)
        except Exception as exc:
            return free_snapshot(
                source="stored_invalid",
                degraded_to_free=True,
                messages=(f"licencia local no verificable: {exc}",),
                verification={"signature": "invalid"},
            )
        return self._snapshot_from_payload(payload, verification=verification, source="stored")

    def activation_request(self) -> dict[str, object]:
        return {
            "schema": "nexo.activation_request",
            "version": "1.0",
            "license_schema": LICENSE_SCHEMA,
            "license_version": LICENSE_VERSION,
            "installation_id_sha256": self.store.installation_fingerprint(),
            "binding_field": "installation_id_sha256",
        }

    def import_license_text(self, raw_license: str) -> LicenseSnapshot:
        text = str(raw_license or "").strip()
        if not text:
            raise ValueError("license requerido")
        try:
            document = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("license debe ser JSON valido") from exc
        if not isinstance(document, dict):
            raise ValueError("license debe ser un objeto JSON")
        payload, verification = self.verifier.verify(document, installation_id_provider=self.store.installation_id)
        snapshot = self._snapshot_from_payload(payload, verification=verification, source="imported")
        self.store.save_document(document)
        return snapshot

    def clear_license(self, confirmation_token: str) -> dict[str, object]:
        if confirmation_token != CLEAR_LICENSE_TOKEN:
            raise ValueError(f"confirmacion requerida: {CLEAR_LICENSE_TOKEN}")
        deleted = self.store.delete()
        snapshot = free_snapshot(source="default_free")
        return {"cleared": deleted, "license": snapshot.to_dict()}

    def _snapshot_from_payload(
        self,
        payload: dict[str, object],
        *,
        verification: dict[str, object],
        source: str,
    ) -> LicenseSnapshot:
        now = _as_utc(self._clock())
        edition = _normalize_edition(str(payload.get("edition") or payload.get("plan") or "free"))
        declared_status = str(payload.get("status") or "active").strip().lower() or "active"
        license_type = str(payload.get("license_type") or payload.get("type") or edition)
        not_before = _parse_datetime(payload.get("not_before"))
        expires_at = _parse_datetime(payload.get("expires_at"))
        issued_at = _parse_datetime(payload.get("issued_at"))
        grace_days = max(_coerce_int(payload.get("offline_grace_days")) or 0, 0)
        messages: list[str] = []
        effective_status = declared_status
        effective_edition = edition
        degraded_to_free = False
        if edition == "free":
            effective_status = "free"
            effective_edition = "free"
        elif declared_status not in {"active", "trial", "grace"}:
            effective_edition = "free"
            degraded_to_free = True
            effective_status = declared_status or "invalid"
            messages.append(f"licencia sin estado activo: {effective_status}")
        elif not_before and now < not_before:
            effective_edition = "free"
            degraded_to_free = True
            effective_status = "not_yet_valid"
            messages.append("licencia aun no valida; se usa Free")
        elif expires_at and now > expires_at:
            grace_until = expires_at + timedelta(days=grace_days)
            if grace_days > 0 and now <= grace_until:
                effective_status = "grace"
                messages.append("licencia expirada dentro de gracia offline")
            else:
                effective_edition = "free"
                degraded_to_free = True
                effective_status = "expired"
                messages.append("licencia expirada; se usa Free")
        if license_type == "subscription" and expires_at is None:
            messages.append("suscripcion sin expires_at: la emision comercial debe fijar expiracion")
        limits = _license_limits(payload)
        feature_overrides = _object_dict(payload.get("features"))
        entitlements = entitlements_for_edition(
            effective_edition,
            feature_overrides=feature_overrides if effective_edition == edition else None,
            limit_overrides=limits if effective_edition == edition else None,
            source=source,
        )
        return LicenseSnapshot(
            edition=edition,
            effective_edition=effective_edition,
            status=effective_status,
            source=source,
            license_type=license_type,
            license_id=_optional_str(payload.get("license_id")),
            customer_id=_optional_str(payload.get("customer_id")),
            issued_at=_format_datetime(issued_at),
            not_before=_format_datetime(not_before),
            expires_at=_format_datetime(expires_at),
            offline_grace_days=grace_days,
            degraded_to_free=degraded_to_free,
            verification=verification,
            entitlements=entitlements,
            messages=tuple(messages),
        )


def default_license_service() -> LicenseService:
    return LicenseService()


def license_enforcement_enabled() -> bool:
    configured = os.environ.get(LICENSE_ENFORCEMENT_ENV)
    if configured is not None:
        return configured.strip().lower() in {"1", "true", "yes", "on"}
    # Commercial builds carry at least one trusted key. An explicit env value
    # remains available to opt development builds into enforcement or advisory.
    return bool(_packaged_public_keys())


def license_enforcement_mode() -> str:
    return "enforced" if license_enforcement_enabled() else "advisory"


def count_limited_jobs(jobs: Iterable[object]) -> int:
    """Cuenta jobs que consumen el limite comercial de misiones persistentes."""
    return sum(1 for job in jobs if _job_status_text(job) not in LICENSE_LIMIT_IGNORED_JOB_STATUSES)


class LicenseGate:
    def __init__(self, service: LicenseService | None = None) -> None:
        self.service = service or default_license_service()

    @property
    def enforced(self) -> bool:
        return license_enforcement_enabled()

    def status_payload(self) -> dict[str, object]:
        payload = self.service.status().to_dict()
        payload["enforcement"] = {"mode": license_enforcement_mode(), "env": LICENSE_ENFORCEMENT_ENV}
        return payload

    def check_feature(self, feature_name: str) -> tuple[bool, str]:
        """Evalua un feature comercial; advisory nunca bloquea el plan Free."""
        if not self.enforced:
            return True, ""
        payload = self.service.status().to_dict()
        entitlements = _object_dict(payload.get("entitlements")) or {}
        features = _object_dict(entitlements.get("features")) or {}
        if features.get(feature_name) is True:
            return True, ""
        edition = str(payload.get("effective_edition") or "free")
        return False, f"feature no disponible: {feature_name} (edicion={edition})"

    def limit_value(self, limit_name: str) -> int | None:
        """Limite numerico efectivo para ``limit_name`` o None si no aplica.

        None cuando el gate esta en advisory, el limite no existe en los
        entitlements o es negativo (convencion enterprise: -1 = sin limite).
        Un int >= 0 es un limite real a aplicar. Misma resolucion que
        check_limit (status -> entitlements -> limits -> _coerce_int),
        expuesta para decisiones check+increment atomicas en los stores de
        uso (C2b: contador de exports de reports).
        """
        if not self.enforced:
            return None
        payload = self.service.status().to_dict()
        entitlements = _object_dict(payload.get("entitlements")) or {}
        limits = _object_dict(entitlements.get("limits")) or {}
        limit = _coerce_int(limits.get(limit_name))
        if limit is None or limit < 0:
            return None
        return limit

    def check_limit(self, limit_name: str, current_count: int) -> tuple[bool, str]:
        if not self.enforced:
            return True, ""
        payload = self.service.status().to_dict()
        entitlements = _object_dict(payload.get("entitlements")) or {}
        limits = _object_dict(entitlements.get("limits")) or {}
        raw_limit = limits.get(limit_name)
        limit = _coerce_int(raw_limit)
        if limit is None or limit < 0:
            return True, ""
        if int(current_count) < limit:
            return True, ""
        edition = str(payload.get("effective_edition") or "free")
        return False, f"limite de licencia alcanzado: {limit_name}={limit} (edicion={edition})"

    def check_job_limit(self, limit_name: str, jobs: Iterable[object]) -> tuple[bool, str]:
        return self.check_limit(limit_name, count_limited_jobs(jobs))


def free_snapshot(
    *,
    source: str,
    degraded_to_free: bool = False,
    messages: tuple[str, ...] = (),
    verification: dict[str, object] | None = None,
) -> LicenseSnapshot:
    return LicenseSnapshot(
        edition="free",
        effective_edition="free",
        status="free",
        source=source,
        license_type="free",
        degraded_to_free=degraded_to_free,
        verification=dict(verification or {}),
        entitlements=entitlements_for_edition("free", source=source),
        messages=messages,
    )


def _validate_document_shape(document: dict[str, object]) -> dict[str, object]:
    if document.get("schema") != LICENSE_SCHEMA:
        raise ValueError("schema de licencia invalido")
    if str(document.get("version") or "") != LICENSE_VERSION:
        raise ValueError("version de licencia no soportada")
    if str(document.get("algorithm") or "").lower() != "ed25519":
        raise ValueError("algoritmo de licencia no soportado")
    for field_name in ("key_id", "signature"):
        if not isinstance(document.get(field_name), str) or not str(document.get(field_name)).strip():
            raise ValueError(f"{field_name} requerido")
    payload = document.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("payload de licencia requerido")
    return dict(payload)


def _public_keys_from_env() -> dict[str, bytes]:
    raw_map = os.environ.get(LICENSE_PUBLIC_KEYS_ENV, "").strip()
    if raw_map:
        parsed = json.loads(raw_map)
        if not isinstance(parsed, dict):
            raise ValueError(f"{LICENSE_PUBLIC_KEYS_ENV} debe ser objeto JSON")
        return _decode_public_key_map(parsed)
    raw_file = os.environ.get(LICENSE_PUBLIC_KEYS_FILE_ENV, "").strip()
    if raw_file:
        parsed = json.loads(Path(raw_file).expanduser().read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError(f"{LICENSE_PUBLIC_KEYS_FILE_ENV} debe apuntar a un objeto JSON")
        return _decode_public_key_map(parsed)
    single = os.environ.get(LICENSE_PUBLIC_KEY_ENV, "").strip()
    if single:
        key_id = os.environ.get(LICENSE_KEY_ID_ENV, "default").strip() or "default"
        return {key_id: _decode_base64url(single)}
    packaged = _packaged_public_keys()
    if packaged:
        return packaged
    return {}


def _decode_public_key_map(parsed: dict[object, object]) -> dict[str, bytes]:
    public_keys: dict[str, bytes] = {}
    for key, value in parsed.items():
        key_text = str(key).strip()
        if key_text:
            public_keys[key_text] = _decode_base64url(str(value))
    return public_keys


def _packaged_public_keys() -> dict[str, bytes]:
    try:
        resource = importlib.resources.files("nexo").joinpath(PACKAGED_PUBLIC_KEYS_FILE)
        if not resource.is_file():
            return {}
        parsed = json.loads(resource.read_text(encoding="utf-8"))
    except (FileNotFoundError, ModuleNotFoundError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return _decode_public_key_map(parsed)


def _canonical_payload(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _decode_base64url(value: str) -> bytes:
    text = str(value).strip()
    padding = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode((text + padding).encode("ascii"))
    except Exception as exc:
        raise ValueError("base64url invalido") from exc


def _installation_hash(installation_id: str) -> str:
    return hashlib.sha256(f"nexo-installation-v1:{installation_id}".encode()).hexdigest()


def _binding_value(payload: dict[str, object]) -> str:
    raw = payload.get("installation_id_sha256") or payload.get("installation_hash")
    return str(raw).strip().lower() if raw else ""


def _license_limits(payload: dict[str, object]) -> dict[str, object]:
    limits = _object_dict(payload.get("limits")) or {}
    for key in ("allowed_users", "allowed_machines", "allowed_repositories"):
        if key in payload:
            limits[key] = payload[key]
    return limits


def _normalize_edition(value: str) -> str:
    normalized = str(value or "free").strip().lower()
    return normalized if normalized in _KNOWN_EDITIONS else "free"


def _coerce_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if not isinstance(value, str):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _object_dict(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return {str(key): item for key, item in value.items()}


def _job_status_text(job: object) -> str:
    if isinstance(job, dict):
        raw_status = job.get("status")
    else:
        raw_status = getattr(job, "status", None)
    return str(raw_status or "").strip().lower()


def _parse_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return _as_utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def _format_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _as_utc(value).isoformat().replace("+00:00", "Z")


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
