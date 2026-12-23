from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from uuid import uuid4

from nexo.contracts import ReasoningEffort
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.models import ALLOWED_PROVIDERS
from nexo.platform_paths import default_nexo_data_dir
from nexo.storage import harden_directory, write_private_text

CONVERSATION_SCOPE_SCHEMA = "nexo.conversation_scope"
CONVERSATION_SCOPE_VERSION = 2
DEFAULT_CONVERSATION_TITLE = "Nueva conversacion"
# Conversacion que usan `nexo run`, `nexo ui` y `nexo status` hasta que la TUI y la CLI
# permitan elegir otra (NEXO-7d6 F3/F7): un solo punto para que ninguna se desalinee.
CLI_CONVERSATION_ID = "cli-default"
MAX_CONVERSATION_TITLE_CHARS = 80
_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MODEL_TARGET_RE = re.compile(r"^(?P<provider>[a-z][a-z0-9_-]{0,31}):(?P<model>[A-Za-z0-9][A-Za-z0-9._:/-]{0,199})$")
_URL_LIKE_MODEL_RE = re.compile(r"^(?:https?|file|ftp|data|javascript|ws|wss):", re.IGNORECASE)
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_STORE_LOCKS_GUARD = threading.Lock()
_STORE_LOCKS: dict[Path, threading.RLock] = {}
LOGGER = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def next_timestamp(previous: str, *, candidate: str | None = None) -> str:
    """Devuelve un timestamp UTC estrictamente posterior incluso si el reloj retrocede."""

    previous_value = _parse_timestamp(previous, field_name="updated_at")
    candidate_value = _parse_timestamp(candidate or _utc_now(), field_name="updated_at")
    if candidate_value <= previous_value:
        candidate_value = previous_value + timedelta(microseconds=1)
    return _format_timestamp(candidate_value)


class PermissionMode(str, Enum):
    ASK = "ask"
    ACCEPT_EDITS = "accept_edits"
    AUTOMATIC = "automatic"

    @classmethod
    def parse(cls, value: object, *, default: PermissionMode | None = None) -> PermissionMode:
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value or "").strip().lower())
        except ValueError:
            return default or cls.ASK


# Red por conversacion (bloque 3e): `/web off|docs|todo`, apagada por defecto.
# off = ninguna web tool; docs = docs_fetch + package_metadata_lookup; todo = ademas web_fetch + web_search.
NETWORK_ACCESS_LEVELS = ("off", "docs", "todo")
DEFAULT_NETWORK_ACCESS = "off"
_NETWORK_ACCESS_ALIASES = {
    "off": "off",
    "no": "off",
    "apagado": "off",
    "apagada": "off",
    "docs": "docs",
    "doc": "docs",
    "documentacion": "docs",
    "todo": "todo",
    "all": "todo",
    "on": "todo",
}


def parse_network_access(value: object, default: str = DEFAULT_NETWORK_ACCESS) -> str:
    """Nivel canonico de red; un valor desconocido cae a ``default`` (lectura tolerante de disco)."""
    return _NETWORK_ACCESS_ALIASES.get(str(value or "").strip().casefold(), default)


@dataclass(frozen=True)
class WorkingDirectoryStatus:
    path: Path
    role: str
    available: bool

    def to_dict(self) -> dict[str, object]:
        return {"path": str(self.path), "role": self.role, "available": self.available}


@dataclass(frozen=True)
class ConversationScope:
    conversation_id: str
    scratch_directory: Path
    # Los campos v1 conservan su orden para no romper constructores posicionales
    # publicados antes de que existiera el contrato v2.
    project_id: str | None = None
    primary_working_directory: Path | None = None
    additional_working_directories: tuple[Path, ...] = ()
    permission_mode: PermissionMode = PermissionMode.ASK
    automatic_warning_accepted: bool = False
    active_search_ids: tuple[str, ...] = ()
    interrupted_job_id: str | None = None
    schema_version: int = CONVERSATION_SCOPE_VERSION
    title: str = DEFAULT_CONVERSATION_TITLE
    created_at: str = field(default_factory=_utc_now)
    updated_at: str = field(default_factory=_utc_now)
    archived_at: str | None = None
    reasoning_effort: ReasoningEffort = ReasoningEffort.MEDIUM
    model_target_id: str = "auto"
    network_access: str = DEFAULT_NETWORK_ACCESS
    policy_generation: int = 1

    def __post_init__(self) -> None:
        _validate_conversation_id(self.conversation_id)
        if type(self.schema_version) is not int or self.schema_version not in {1, CONVERSATION_SCOPE_VERSION}:
            raise ValueError("schema_version de conversacion invalida")
        if self.schema_version == 1:
            object.__setattr__(self, "schema_version", CONVERSATION_SCOPE_VERSION)
        if type(self.automatic_warning_accepted) is not bool:
            raise ValueError("automatic_warning_accepted debe ser bool")
        permission_mode = self.permission_mode
        if not isinstance(permission_mode, PermissionMode):
            permission_mode = PermissionMode.parse(permission_mode)
            object.__setattr__(self, "permission_mode", permission_mode)
        if permission_mode is PermissionMode.AUTOMATIC and not self.automatic_warning_accepted:
            raise ValueError("El modo automatic requiere aceptar la advertencia reforzada")
        normalized_title = _validate_title(self.title)
        object.__setattr__(self, "title", normalized_title)
        effort = self.reasoning_effort
        if not isinstance(effort, ReasoningEffort):
            effort = ReasoningEffort.from_value(str(effort))
        if effort is None:
            raise ValueError("reasoning_effort invalido")
        object.__setattr__(self, "reasoning_effort", effort)
        object.__setattr__(self, "model_target_id", validate_model_target_id(self.model_target_id))
        if self.network_access not in NETWORK_ACCESS_LEVELS:
            raise ValueError("network_access invalido")
        if type(self.policy_generation) is not int or self.policy_generation < 1:
            raise ValueError("policy_generation invalida")
        created = _parse_timestamp(self.created_at, field_name="created_at")
        updated = _parse_timestamp(self.updated_at, field_name="updated_at")
        if updated < created:
            raise ValueError("updated_at no puede ser anterior a created_at")
        object.__setattr__(self, "created_at", _format_timestamp(created))
        object.__setattr__(self, "updated_at", _format_timestamp(updated))
        if self.archived_at is not None:
            archived = _parse_timestamp(self.archived_at, field_name="archived_at")
            if archived < created:
                raise ValueError("archived_at no puede ser anterior a created_at")
            object.__setattr__(self, "archived_at", _format_timestamp(archived))

    @property
    def has_project(self) -> bool:
        return bool(self.project_id and self.primary_working_directory)

    @property
    def active_working_directories(self) -> tuple[Path, ...]:
        values: list[Path] = []
        if self.primary_working_directory is not None:
            values.append(self.primary_working_directory)
        values.extend(self.additional_working_directories)
        return tuple(values)

    def working_directory_statuses(self) -> tuple[WorkingDirectoryStatus, ...]:
        statuses: list[WorkingDirectoryStatus] = []
        if self.primary_working_directory is not None:
            statuses.append(
                WorkingDirectoryStatus(
                    path=self.primary_working_directory,
                    role="primary",
                    available=self.primary_working_directory.is_dir(),
                )
            )
        statuses.extend(
            WorkingDirectoryStatus(path=path, role="additional", available=path.is_dir())
            for path in self.additional_working_directories
        )
        return tuple(statuses)

    def with_primary_working_directory(self, path: Path | str | None) -> ConversationScope:
        resolved = _resolve_optional_path(path)
        additional = tuple(item for item in self.additional_working_directories if item != resolved)
        project_id = self.project_id if resolved == self.primary_working_directory else None
        return self._replace_changed(
            primary_working_directory=resolved,
            additional_working_directories=additional,
            project_id=project_id,
        )

    def with_additional_working_directory(self, path: Path | str) -> ConversationScope:
        resolved = _resolve_path(path)
        if resolved == self.primary_working_directory or resolved in self.additional_working_directories:
            return self
        return self._replace_changed(additional_working_directories=(*self.additional_working_directories, resolved))

    def without_working_directory(self, path: Path | str) -> ConversationScope:
        resolved = _resolve_path(path)
        if resolved == self.primary_working_directory:
            return self._replace_changed(primary_working_directory=None, project_id=None)
        return self._replace_changed(
            additional_working_directories=tuple(
                item for item in self.additional_working_directories if item != resolved
            ),
        )

    def open_as_project(self, path: Path | str, *, data_root: Path | None = None) -> ConversationScope:
        resolved = _resolve_path(path)
        if not resolved.is_dir():
            raise FileNotFoundError(f"No existe la carpeta de proyecto: {resolved}")
        if is_technical_nexo_path(resolved, data_root=data_root):
            raise ValueError("La carpeta tecnica de datos de Nexo no puede abrirse como proyecto.")
        additional = tuple(item for item in self.additional_working_directories if item != resolved)
        return self._replace_changed(
            primary_working_directory=resolved,
            additional_working_directories=additional,
            project_id=_project_id_for(resolved),
        )

    def close_project(self) -> ConversationScope:
        return self._replace_changed(project_id=None)

    def with_permission_mode(
        self,
        mode: PermissionMode | str,
        *,
        warning_accepted: bool | None = None,
    ) -> ConversationScope:
        normalized = PermissionMode.parse(mode)
        if warning_accepted is not None and type(warning_accepted) is not bool:
            raise TypeError("warning_accepted debe ser bool")
        accepted = self.automatic_warning_accepted
        if normalized is PermissionMode.AUTOMATIC:
            if warning_accepted is not None:
                accepted = accepted or warning_accepted
            if not accepted:
                raise ValueError("El modo automatic requiere aceptar la advertencia reforzada")
        return self._replace_changed(permission_mode=normalized, automatic_warning_accepted=accepted)

    def with_active_search(self, search_id: str) -> ConversationScope:
        normalized = str(search_id or "").strip()
        if not normalized or normalized in self.active_search_ids:
            return self
        return self._replace_changed(active_search_ids=(*self.active_search_ids, normalized))

    def without_active_search(self, search_id: str) -> ConversationScope:
        return self._replace_changed(
            active_search_ids=tuple(item for item in self.active_search_ids if item != search_id),
        )

    def with_reasoning_effort(self, effort: ReasoningEffort | str) -> ConversationScope:
        normalized = effort if isinstance(effort, ReasoningEffort) else ReasoningEffort.from_value(str(effort))
        if normalized is None:
            raise ValueError("reasoning_effort invalido")
        return self._replace_changed(reasoning_effort=normalized)

    def with_model_target(self, model_target_id: str) -> ConversationScope:
        return self._replace_changed(model_target_id=validate_model_target_id(model_target_id))

    def with_network_access(self, level: str) -> ConversationScope:
        normalized = parse_network_access(level, default="")
        if normalized not in NETWORK_ACCESS_LEVELS:
            raise ValueError("network_access invalido")
        return self._replace_changed(network_access=normalized)

    def _replace_changed(self, **changes: object) -> ConversationScope:
        candidate = replace(self, **changes)
        if candidate == self:
            return self
        if "policy_generation" not in changes and any(
            key
            in {
                "permission_mode",
                "project_id",
                "primary_working_directory",
                "additional_working_directories",
                "network_access",
            }
            for key in changes
        ):
            changes["policy_generation"] = self.policy_generation + 1
            candidate = replace(self, **changes)
        return replace(candidate, updated_at=next_timestamp(self.updated_at))

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": CONVERSATION_SCOPE_SCHEMA,
            "schema_version": self.schema_version,
            "conversation_id": self.conversation_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "archived_at": self.archived_at,
            "reasoning_effort": self.reasoning_effort.value,
            "model_target_id": self.model_target_id,
            "project_id": self.project_id,
            "scratch_directory": str(self.scratch_directory),
            "primary_working_directory": (
                str(self.primary_working_directory) if self.primary_working_directory is not None else None
            ),
            "additional_working_directories": [str(path) for path in self.additional_working_directories],
            "permission_mode": self.permission_mode.value,
            "automatic_warning_accepted": self.automatic_warning_accepted,
            "network_access": self.network_access,
            "policy_generation": self.policy_generation,
            "active_search_ids": list(self.active_search_ids),
            "interrupted_job_id": self.interrupted_job_id,
        }


class ConversationScopeStore:
    def __init__(self, data_root: Path | None = None) -> None:
        self.data_root = (data_root or default_nexo_data_dir()).expanduser().resolve()
        self.conversations_root = self.data_root / "conversations"
        if self.conversations_root.exists() and is_link_or_reparse_point(self.conversations_root):
            raise ValueError("El root privado de conversaciones no es seguro")
        self.conversations_root.mkdir(parents=True, exist_ok=True)
        if is_link_or_reparse_point(self.conversations_root):
            raise ValueError("El root privado de conversaciones no es seguro")
        self._conversations_root_canonical = self.conversations_root.resolve(strict=True)
        self._conversations_root_identity = _path_identity(self.conversations_root)
        harden_directory(self.data_root)
        harden_directory(self.conversations_root)
        with _STORE_LOCKS_GUARD:
            self._lock = _STORE_LOCKS.setdefault(self.data_root, threading.RLock())

    def conversation_dir(self, conversation_id: str) -> Path:
        return self.conversations_root / _validate_conversation_id(conversation_id)

    def scope_file(self, conversation_id: str) -> Path:
        return self.conversation_dir(conversation_id) / "scope.json"

    def create(
        self,
        conversation_id: str | None = None,
        *,
        title: str = DEFAULT_CONVERSATION_TITLE,
    ) -> ConversationScope:
        normalized_id = _validate_conversation_id(conversation_id or uuid4().hex)
        with self._lock:
            self._assert_private_root()
            conversation_dir = self.conversation_dir(normalized_id)
            if conversation_dir.exists() or is_link_or_reparse_point(conversation_dir):
                raise FileExistsError(f"La conversacion ya existe: {normalized_id}")
            conversation_dir.mkdir(parents=False)
            created_identity = _path_identity(conversation_dir)
            try:
                self._validate_conversation_dir(normalized_id)
                scratch = conversation_dir / "scratch"
                scratch.mkdir(parents=False)
                self._validate_scratch_directory(normalized_id)
                harden_directory(conversation_dir)
                harden_directory(scratch)
                timestamp = _utc_now()
                scope = ConversationScope(
                    conversation_id=normalized_id,
                    scratch_directory=scratch.resolve(),
                    title=title,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                self.save(scope)
                return scope
            except Exception:
                self._rollback_created_directory(conversation_dir, expected_identity=created_identity)
                raise

    def get_or_create(self, conversation_id: str | None = None) -> ConversationScope:
        normalized_id = _validate_conversation_id(conversation_id or uuid4().hex)
        with self._lock:
            if self.scope_file(normalized_id).exists():
                return self.load(normalized_id)
            return self.create(normalized_id)

    def load(self, conversation_id: str) -> ConversationScope:
        normalized_id = _validate_conversation_id(conversation_id)
        target = self.scope_file(normalized_id)
        with self._lock:
            self._validate_conversation_dir(normalized_id)
            if is_link_or_reparse_point(target):
                raise ValueError("scope.json no puede ser un enlace")
            try:
                migration_timestamp = _timestamp_from_mtime(target)
                payload = json.loads(target.read_text(encoding="utf-8", errors="strict"))
            except FileNotFoundError:
                raise
            except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as exc:
                raise ValueError(f"Estado de conversacion invalido: {target}") from exc
            if not isinstance(payload, dict):
                raise ValueError(f"Estado de conversacion invalido: {target}")
            persisted_version = _schema_version(payload)
            scope = self._scope_from_payload(
                normalized_id,
                payload,
                migration_timestamp=migration_timestamp,
            )
            if scope.scratch_directory.exists() and is_link_or_reparse_point(scope.scratch_directory):
                raise ValueError("scratch no puede ser un enlace")
            scope.scratch_directory.mkdir(parents=False, exist_ok=True)
            self._validate_scratch_directory(normalized_id)
            harden_directory(scope.scratch_directory)
            if persisted_version < CONVERSATION_SCOPE_VERSION:
                self.save(scope)
            return scope

    def save(self, scope: ConversationScope) -> None:
        with self._lock:
            conversation_id = _validate_conversation_id(scope.conversation_id)
            expected_dir = self.conversation_dir(conversation_id)
            self._validate_conversation_dir(conversation_id)
            expected_scratch = (expected_dir / "scratch").resolve()
            if scope.scratch_directory.resolve() != expected_scratch:
                raise ValueError("scratch_directory debe pertenecer al directorio privado de la conversacion")
            if expected_scratch.exists() and is_link_or_reparse_point(expected_scratch):
                raise ValueError("scratch no puede ser un enlace")
            expected_scratch.mkdir(parents=False, exist_ok=True)
            self._validate_scratch_directory(conversation_id)
            target = self.scope_file(conversation_id)
            if target.exists() and is_link_or_reparse_point(target):
                raise ValueError("scope.json no puede ser un enlace")
            harden_directory(expected_dir)
            harden_directory(expected_scratch)
            rendered = json.dumps(scope.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            write_private_text(target, rendered, retries=3)

    def rollback_create(self, scope: ConversationScope) -> None:
        """Retira un scope recien creado solo si nadie lo modifico desde su alta."""

        with self._lock:
            conversation_id = _validate_conversation_id(scope.conversation_id)
            conversation_dir = self.conversation_dir(conversation_id)
            if not conversation_dir.exists() and not is_link_or_reparse_point(conversation_dir):
                return
            current = self.load(conversation_id)
            if current != scope:
                raise ValueError("La conversacion cambio antes del rollback de creacion")
            self._rollback_created_directory(
                conversation_dir,
                expected_identity=_path_identity(conversation_dir),
            )

    def _rollback_created_directory(
        self,
        conversation_dir: Path,
        *,
        expected_identity: tuple[int, int],
    ) -> None:
        try:
            self._assert_private_root()
            if not conversation_dir.exists() or is_link_or_reparse_point(conversation_dir):
                return
            resolved = conversation_dir.resolve(strict=True)
            if resolved.parent != self._conversations_root_canonical:
                return
            if _path_identity(conversation_dir) != expected_identity:
                return
            shutil.rmtree(conversation_dir)
        except (OSError, ValueError) as exc:
            LOGGER.warning("No se pudo revertir la creacion incompleta de %s: %s", conversation_dir, exc)

    def _assert_private_root(self) -> None:
        if is_link_or_reparse_point(self.conversations_root):
            raise ValueError("El root privado de conversaciones no es seguro")
        if self.conversations_root.resolve(strict=True) != self._conversations_root_canonical:
            raise ValueError("El root privado de conversaciones cambio")
        if _path_identity(self.conversations_root) != self._conversations_root_identity:
            raise ValueError("El root privado de conversaciones cambio")

    def _validate_conversation_dir(self, conversation_id: str) -> Path:
        self._assert_private_root()
        target = self.conversation_dir(conversation_id)
        if not target.exists():
            raise FileNotFoundError(target)
        if is_link_or_reparse_point(target):
            raise ValueError("La ruta de conversacion no es segura")
        resolved = target.resolve(strict=True)
        if resolved.parent != self._conversations_root_canonical:
            raise ValueError("La ruta de conversacion sale del root privado")
        return resolved

    def _validate_scratch_directory(self, conversation_id: str) -> Path:
        conversation_dir = self._validate_conversation_dir(conversation_id)
        scratch = self.conversation_dir(conversation_id) / "scratch"
        if is_link_or_reparse_point(scratch):
            raise ValueError("scratch no puede ser un enlace")
        resolved = scratch.resolve(strict=True)
        if resolved.parent != conversation_dir:
            raise ValueError("scratch sale del directorio privado de la conversacion")
        return resolved

    def update(
        self,
        conversation_id: str,
        transform: Callable[[ConversationScope], ConversationScope],
    ) -> ConversationScope:
        """Aplica una transicion lectura-modificacion-escritura sin perder campos concurrentes."""

        normalized_id = _validate_conversation_id(conversation_id)
        with self._lock:
            current = self.load(normalized_id)
            updated = transform(current)
            if not isinstance(updated, ConversationScope):
                raise TypeError("La transicion debe devolver ConversationScope")
            if updated.conversation_id != normalized_id:
                raise ValueError("La transicion no puede cambiar conversation_id")
            if updated == current:
                return current
            if updated.updated_at <= current.updated_at:
                updated = replace(updated, updated_at=next_timestamp(current.updated_at))
            self.save(updated)
            return updated

    def _scope_from_payload(
        self,
        conversation_id: str,
        payload: dict[str, object],
        *,
        migration_timestamp: str,
    ) -> ConversationScope:
        version = _schema_version(payload)
        if version > CONVERSATION_SCOPE_VERSION:
            raise ValueError(f"Version de ConversationScope no soportada: {version}")
        schema = payload.get("schema")
        if version == 0 and schema is None:
            schema = CONVERSATION_SCOPE_SCHEMA
        if type(schema) is not str or schema != CONVERSATION_SCOPE_SCHEMA:
            raise ValueError("Schema de ConversationScope no soportado")
        embedded_raw = payload.get("conversation_id")
        embedded_id = embedded_raw if type(embedded_raw) is str else ""
        if version >= 1 and embedded_id != conversation_id:
            raise ValueError("conversation_id persistido no coincide")
        scratch = (self.conversation_dir(conversation_id) / "scratch").resolve()
        if version <= 0:
            return self._migrate_legacy(
                conversation_id,
                scratch,
                payload,
                migration_timestamp=migration_timestamp,
            )

        primary = _resolve_optional_path(payload.get("primary_working_directory"))
        if primary is not None and is_technical_nexo_path(primary, data_root=self.data_root):
            primary = None
        additional = _path_tuple(payload.get("additional_working_directories"))
        additional = tuple(
            path
            for path in additional
            if path != primary and not is_technical_nexo_path(path, data_root=self.data_root)
        )
        project_id = str(payload.get("project_id", "") or "").strip() or None
        if primary is None:
            project_id = None
        automatic_warning_accepted = payload.get("automatic_warning_accepted", False) is True
        raw_generation = payload.get("policy_generation", 1)
        if type(raw_generation) is not int or raw_generation < 1:
            raise ValueError("policy_generation invalida")
        policy_generation = raw_generation
        permission_mode = PermissionMode.parse(payload.get("permission_mode"))
        if permission_mode is PermissionMode.AUTOMATIC and not automatic_warning_accepted:
            # Un archivo editado/corrupto no puede fabricar la aceptacion de la
            # advertencia reforzada. Solo las transiciones de PermissionModePolicy
            # pueden persistir Automatico de forma valida.
            permission_mode = PermissionMode.ASK
            policy_generation = raw_generation + 1
        if version == 1:
            title = DEFAULT_CONVERSATION_TITLE
            created_at = migration_timestamp
            updated_at = migration_timestamp
            archived_at = None
            reasoning_effort = ReasoningEffort.MEDIUM
            model_target_id = "auto"
        else:
            title = _validate_title(payload.get("title"))
            created_at = str(payload.get("created_at", "") or "")
            updated_at = str(payload.get("updated_at", "") or "")
            archived_at = str(payload.get("archived_at", "") or "") or None
            reasoning_effort = ReasoningEffort.from_value(str(payload.get("reasoning_effort", "") or ""))
            if reasoning_effort is None:
                raise ValueError("reasoning_effort invalido")
            model_target_id = validate_model_target_id(str(payload.get("model_target_id", "") or ""))
        return ConversationScope(
            conversation_id=conversation_id,
            title=title,
            created_at=created_at,
            updated_at=updated_at,
            archived_at=archived_at,
            reasoning_effort=reasoning_effort,
            model_target_id=model_target_id,
            project_id=project_id,
            scratch_directory=scratch,
            primary_working_directory=primary,
            additional_working_directories=_dedupe_paths(additional),
            permission_mode=permission_mode,
            automatic_warning_accepted=automatic_warning_accepted,
            network_access=parse_network_access(payload.get("network_access")),
            policy_generation=policy_generation,
            active_search_ids=_string_tuple(payload.get("active_search_ids")),
            interrupted_job_id=str(payload.get("interrupted_job_id", "") or "").strip() or None,
        )

    def _migrate_legacy(
        self,
        conversation_id: str,
        scratch: Path,
        payload: dict[str, object],
        *,
        migration_timestamp: str,
    ) -> ConversationScope:
        primary = _resolve_optional_path(payload.get("primary_working_directory"))
        explicitly_selected = payload.get("project_selected_explicitly") is True
        preserve_project = bool(
            explicitly_selected
            and primary is not None
            and primary.is_dir()
            and not is_technical_nexo_path(primary, data_root=self.data_root)
        )
        project_id = str(payload.get("project_id", "") or "").strip() or None
        if not preserve_project:
            primary = None
            project_id = None
        elif project_id is None and primary is not None:
            project_id = _project_id_for(primary)
        return ConversationScope(
            conversation_id=conversation_id,
            created_at=migration_timestamp,
            updated_at=migration_timestamp,
            project_id=project_id,
            scratch_directory=scratch,
            primary_working_directory=primary,
            permission_mode=PermissionMode.ASK,
            automatic_warning_accepted=False,
        )


def is_technical_nexo_path(path: Path | str, *, data_root: Path | None = None) -> bool:
    candidate = _resolve_path(path)
    roots: list[Path] = []
    if data_root is not None:
        roots.append(Path(data_root).expanduser().resolve())
    for variable in ("LOCALAPPDATA", "APPDATA"):
        raw = os.environ.get(variable, "").strip()
        if raw:
            base = Path(raw).expanduser().resolve()
            roots.extend((base / "Nexo", base / "nexo-desktop"))
    roots.append(default_nexo_data_dir())
    if candidate.name.casefold() == "nexo-desktop":
        return True
    return any(_is_same_or_within(candidate, root) for root in roots)


def _is_same_or_within(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _validate_conversation_id(value: str) -> str:
    normalized = str(value or "").strip()
    if not _CONVERSATION_ID_RE.fullmatch(normalized):
        raise ValueError("conversation_id invalido")
    if normalized.endswith(".") or normalized.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise ValueError("conversation_id invalido")
    return normalized


def validate_conversation_id(value: str) -> str:
    return _validate_conversation_id(value)


def validate_model_target_id(value: str) -> str:
    raw = str(value or "")
    if any(ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ValueError("model_target_id invalido")
    normalized = raw.strip()
    if normalized == "auto":
        return normalized
    match = _MODEL_TARGET_RE.fullmatch(normalized)
    model = match.group("model") if match is not None else ""
    if (
        match is None
        or match.group("provider") not in (ALLOWED_PROVIDERS - {"none"})
        or "://" in model
        or _URL_LIKE_MODEL_RE.match(model) is not None
    ):
        raise ValueError("model_target_id invalido")
    return normalized


def _validate_title(value: object) -> str:
    title = " ".join(str(value or "").split())
    if not title or len(title) > MAX_CONVERSATION_TITLE_CHARS:
        raise ValueError("Titulo de conversacion invalido")
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in title):
        raise ValueError("Titulo de conversacion invalido")
    return title


def _parse_timestamp(value: str, *, field_name: str) -> datetime:
    raw = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} invalido") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} debe incluir zona UTC")
    return parsed.astimezone(timezone.utc)


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _timestamp_from_mtime(path: Path) -> str:
    try:
        value = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    except OSError:
        value = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return _format_timestamp(value)


def _path_identity(path: Path) -> tuple[int, int]:
    metadata = path.stat(follow_symlinks=False)
    return metadata.st_dev, metadata.st_ino


def _resolve_optional_path(value: object) -> Path | None:
    if value is None or not str(value).strip():
        return None
    return _resolve_path(str(value))


def _resolve_path(value: Path | str) -> Path:
    return Path(value).expanduser().resolve()


def _path_tuple(value: object) -> tuple[Path, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(_resolve_path(str(item)) for item in value if str(item or "").strip())


def _dedupe_paths(paths: tuple[Path, ...]) -> tuple[Path, ...]:
    return tuple(dict.fromkeys(paths))


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in value if str(item or "").strip()))


def _schema_version(payload: dict[str, object]) -> int:
    value = payload.get("schema_version")
    if value is None:
        if "schema" in payload:
            raise ValueError("schema_version de conversacion invalida")
        return 0
    if type(value) is not int or value not in {0, 1, CONVERSATION_SCOPE_VERSION}:
        raise ValueError("schema_version de conversacion invalida")
    return value


def _project_id_for(path: Path) -> str:
    digest = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()
    return digest[:24]
