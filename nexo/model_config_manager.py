from __future__ import annotations

import copy
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from nexo.config import Settings
from nexo.models import (
    ALLOWED_SELECTION_MODES,
    MODEL_PROFILE_KEYS,
    MODEL_SELECTION_KEYS,
    ModelRegistry,
    _load_yaml_like,
    _parse_bool,
    _validate_profiles_payload,
    yaml,
)
from nexo.package_resources import read_packaged_default_text
from nexo.storage import atomic_write_text

LOGGER = logging.getLogger(__name__)


def _deep_merge_dicts(base: dict[str, object], override: dict[str, object]) -> dict[str, object]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dicts(
                merged.get(key, {}) if isinstance(merged.get(key), dict) else {},
                value,
            )
        else:
            merged[key] = copy.deepcopy(value)
    return merged


@dataclass
class ModelConfigManager:
    settings: Settings
    project_root: Path
    data_dir: Path
    defaults_file: Path
    user_file: Path
    data_user_file: Path
    session_overrides: dict[str, object] = field(default_factory=dict)
    last_load_errors: tuple[str, ...] = ()

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        project_root: Path,
        data_dir: Path,
    ) -> ModelConfigManager:
        defaults_file = Path(settings.models_file)
        if not defaults_file.is_absolute():
            defaults_file = (project_root / defaults_file).resolve()
        return cls(
            settings=settings,
            project_root=project_root.resolve(),
            data_dir=data_dir.resolve(),
            defaults_file=defaults_file,
            user_file=(project_root / "user_models.yaml").resolve(),
            data_user_file=(data_dir / "config" / "user_models.yaml").resolve(),
        )

    def load_registry(self) -> ModelRegistry:
        payload, sources, errors = self._merged_payload()
        registry = ModelRegistry.from_payload(
            payload,
            fallback_model=self.settings.ollama_model,
            source_files=sources,
            load_errors=errors,
        )
        self.last_load_errors = errors
        for issue in registry.diagnostics():
            LOGGER.warning("model config %s: %s", issue.severity, issue.message)
        for error in errors:
            LOGGER.warning("model config warning: %s", error)
        return registry

    def reload_into(self, model_caller) -> ModelRegistry:
        registry = self.load_registry()
        if hasattr(model_caller, "reload_registry"):
            model_caller.reload_registry(registry)
        return registry

    def update_selection(
        self,
        *,
        mode: str | None = None,
        default_backend: str | None = None,
        allow_runtime_switching: bool | None = None,
        fallback_order: tuple[str, ...] | None = None,
        persist: bool = True,
    ) -> Path:
        payload = self._load_user_payload_for_update(persist=persist)
        selection = payload.get("model_selection")
        if not isinstance(selection, dict):
            selection = {}
        if mode is not None:
            selection["mode"] = str(mode).strip().lower()
        if default_backend is not None:
            selection["default_backend"] = str(default_backend).strip()
        if allow_runtime_switching is not None:
            selection["allow_runtime_switching"] = bool(allow_runtime_switching)
        if fallback_order is not None:
            selection["fallback_order"] = list(fallback_order)
        payload["model_selection"] = selection
        if persist:
            self._write_user_payload(payload)
        else:
            self.session_overrides = _deep_merge_dicts(self.session_overrides, {"model_selection": selection})
        return self.user_file

    def update_profile(
        self,
        alias: str,
        updates: dict[str, object],
        *,
        persist: bool = True,
    ) -> Path:
        payload = self._load_user_payload_for_update(persist=persist)
        section = payload.get(alias)
        if not isinstance(section, dict):
            section = {}
        section.update(copy.deepcopy(updates))
        payload[alias] = section
        if persist:
            self._write_user_payload(payload)
        else:
            self.session_overrides = _deep_merge_dicts(self.session_overrides, {alias: section})
        return self.user_file

    def update_advanced(
        self,
        alias: str,
        key: str,
        value: object,
        *,
        persist: bool = True,
    ) -> Path:
        payload = self._load_user_payload_for_update(persist=persist)
        section = payload.get(alias)
        if not isinstance(section, dict):
            section = {}
        advanced = section.get("advanced")
        if not isinstance(advanced, dict):
            advanced = {}
        advanced[str(key)] = value
        section["advanced"] = advanced
        payload[alias] = section
        if persist:
            self._write_user_payload(payload)
        else:
            self.session_overrides = _deep_merge_dicts(self.session_overrides, {alias: {"advanced": advanced}})
        return self.user_file

    def set_session_override(self, payload: dict[str, object]) -> None:
        self.session_overrides = _deep_merge_dicts(self.session_overrides, payload)

    def clear_session_overrides(self) -> None:
        self.session_overrides = {}

    def describe_sources(self) -> dict[str, object]:
        return {
            "defaults_file": str(self.defaults_file),
            "user_file": str(self.user_file),
            "data_user_file": str(self.data_user_file),
            "load_errors": list(self.last_load_errors),
        }

    def _merged_payload(self) -> tuple[dict[str, object], tuple[str, ...], tuple[str, ...]]:
        payload: dict[str, object] = {}
        sources: list[str] = []
        errors: list[str] = []
        default_loaded = self._read_config_file(self.defaults_file, allow_missing=True)
        if default_loaded is None:
            packaged_default = self._read_packaged_defaults()
            if packaged_default is not None:
                loaded_payload, source = packaged_default
                payload = _deep_merge_dicts(payload, loaded_payload)
                sources.append(source)
        elif isinstance(default_loaded, tuple):
            errors.append(default_loaded[0])
        else:
            payload = _deep_merge_dicts(payload, default_loaded)
            sources.append(str(self.defaults_file))
        for path in (self.user_file, self.data_user_file):
            loaded = self._read_config_file(path, allow_missing=True)
            if loaded is None:
                continue
            if isinstance(loaded, tuple):
                errors.append(loaded[0])
                continue
            payload = _deep_merge_dicts(payload, loaded)
            sources.append(str(path))
        env_payload = self._env_overrides()
        if env_payload:
            payload = _deep_merge_dicts(payload, env_payload)
        if self.session_overrides:
            payload = _deep_merge_dicts(payload, self.session_overrides)
        return payload, tuple(sources), tuple(errors)

    def _read_packaged_defaults(self) -> tuple[dict[str, object], str] | None:
        packaged = read_packaged_default_text("models.yaml")
        if packaged is None:
            return None
        raw_text, source = packaged
        loaded: dict[str, object] = dict(_load_yaml_like(raw_text))
        _validate_profiles_payload(loaded)
        return loaded, source

    def _read_config_file(
        self,
        path: Path,
        *,
        allow_missing: bool,
    ) -> dict[str, object] | tuple[str] | None:
        if not path.exists():
            if allow_missing:
                return None
            raise FileNotFoundError(path)
        try:
            raw_text = path.read_text(encoding="utf-8")
            loaded = _load_yaml_like(raw_text)
            if path == self.defaults_file:
                _validate_profiles_payload(loaded)
            else:
                _validate_partial_override_payload(loaded, path.name)
            return loaded
        except Exception as exc:
            if path == self.defaults_file:
                raise
            return (f"{path.name} corrupto: {exc}",)

    def _load_user_payload_for_update(self, *, persist: bool = True) -> dict[str, object]:
        loaded = self._read_config_file(self.user_file, allow_missing=True)
        if isinstance(loaded, tuple):
            if persist:
                raise ValueError(
                    f"No se puede actualizar {self.user_file.name}: {loaded[0]}. "
                    "Corrige o elimina el archivo antes de persistir cambios."
                )
            LOGGER.warning("Se ignoró temporalmente %s por error: %s", self.user_file.name, loaded[0])
            return {}
        return dict(loaded or {})

    def _write_user_payload(self, payload: dict[str, object]) -> None:
        self.user_file.parent.mkdir(parents=True, exist_ok=True)
        if yaml is not None:
            text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
        else:
            text = self._render_yaml_like(payload)
        atomic_write_text(self.user_file, text)

    def _env_overrides(self) -> dict[str, object]:
        payload: dict[str, object] = {}
        selection: dict[str, object] = {}
        if os.getenv("NEXO_MODEL_SELECTION_MODE", "").strip():
            selection["mode"] = os.getenv("NEXO_MODEL_SELECTION_MODE", "").strip().lower()
        if os.getenv("NEXO_DEFAULT_BACKEND", "").strip():
            selection["default_backend"] = os.getenv("NEXO_DEFAULT_BACKEND", "").strip()
        if os.getenv("NEXO_ALLOW_RUNTIME_SWITCHING", "").strip():
            selection["allow_runtime_switching"] = _parse_bool(
                os.getenv("NEXO_ALLOW_RUNTIME_SWITCHING", "").strip(),
                default=True,
            )
        if os.getenv("NEXO_FALLBACK_ORDER", "").strip():
            selection["fallback_order"] = [
                part.strip() for part in os.getenv("NEXO_FALLBACK_ORDER", "").split(",") if part.strip()
            ]
        if selection:
            payload["model_selection"] = selection
        if os.getenv("OLLAMA_MODEL", "").strip():
            for alias in ("local_default", "local_fast"):
                payload.setdefault(alias, {})
                if isinstance(payload[alias], dict):
                    payload[alias]["model"] = os.getenv("OLLAMA_MODEL", "").strip()
        if os.getenv("NEXO_LOCAL_CPP_BASE_URL", "").strip():
            payload.setdefault("local_cpp", {})
            if isinstance(payload["local_cpp"], dict):
                payload["local_cpp"]["base_url"] = os.getenv("NEXO_LOCAL_CPP_BASE_URL", "").strip()
        if os.getenv("NEXO_LOCAL_CPP_MODEL", "").strip():
            payload.setdefault("local_cpp", {})
            if isinstance(payload["local_cpp"], dict):
                payload["local_cpp"]["model"] = os.getenv("NEXO_LOCAL_CPP_MODEL", "").strip()
        return payload

    def _render_yaml_like(self, payload: dict[str, object]) -> str:
        lines: list[str] = []
        for key, value in payload.items():
            lines.extend(self._render_pair(key, value, indent=0))
        return "\n".join(lines) + "\n"

    def _render_pair(self, key: str, value: object, *, indent: int) -> list[str]:
        prefix = " " * indent
        if isinstance(value, dict):
            lines = [f"{prefix}{key}:"]
            for child_key, child_value in value.items():
                lines.extend(self._render_pair(str(child_key), child_value, indent=indent + 2))
            return lines
        if isinstance(value, list):
            lines = [f"{prefix}{key}:"]
            for item in value:
                lines.append(f"{prefix}  - {self._render_scalar(item)}")
            return lines
        return [f"{prefix}{key}: {self._render_scalar(value)}"]

    @staticmethod
    def _render_scalar(value: object) -> str:
        if value is None:
            return '""'
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        text = str(value)
        if not text:
            return '""'
        if any(char in text for char in " :#[]{}") or text.strip() != text:
            escaped = text.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'
        return text


def parse_advanced_value(raw_value: str) -> object:
    lowered = raw_value.strip().lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    try:
        if "." in raw_value:
            return float(raw_value)
        return int(raw_value)
    except ValueError:
        return raw_value


def _validate_partial_override_payload(data: object, source_name: str) -> None:
    if not isinstance(data, dict):
        raise ValueError(f"{source_name} debe contener un mapping de perfiles.")
    for name, raw in data.items():
        normalized = str(name).strip()
        if normalized == "model_selection":
            _validate_partial_selection(raw, source_name)
            continue
        if not isinstance(raw, dict):
            raise ValueError(f"{source_name} perfil {normalized} debe ser un mapping.")
        unknown = sorted(str(key) for key in raw if str(key) not in MODEL_PROFILE_KEYS)
        if unknown:
            raise ValueError(f"{source_name} perfil {normalized} contiene campo(s) desconocidos: {', '.join(unknown)}.")


def _validate_partial_selection(raw: object, source_name: str) -> None:
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError(f"{source_name} model_selection debe ser un mapping.")
    unknown = sorted(str(key) for key in raw if str(key) not in MODEL_SELECTION_KEYS)
    if unknown:
        raise ValueError(f"{source_name} model_selection contiene campo(s) desconocidos: {', '.join(unknown)}.")
    mode = str(raw.get("mode", "")).strip().lower()
    if mode and mode not in ALLOWED_SELECTION_MODES:
        raise ValueError(f"{source_name} model_selection usa mode no permitido: {mode!r}.")
