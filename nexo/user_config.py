from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from nexo.storage import atomic_write_text

VALID_REASONING_EFFORTS = {"none", "low", "medium", "high", "xhigh"}


def default_user_config_path() -> Path:
    override = os.getenv("NEXO_USER_CONFIG", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    appdata = os.getenv("APPDATA", "").strip()
    if appdata:
        return (Path(appdata) / "Nexo" / "user_config.json").resolve()
    return (Path.home() / ".config" / "nexo" / "user_config.json").resolve()


@dataclass(frozen=True)
class UserPreferenceConfig:
    default_reasoning_effort: str = ""

    def to_dict(self) -> dict[str, object]:
        return {"default_reasoning_effort": self.default_reasoning_effort}

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> UserPreferenceConfig:
        effort = str(payload.get("default_reasoning_effort", "") or "").strip().lower()
        if effort and effort not in VALID_REASONING_EFFORTS:
            effort = ""
        return cls(default_reasoning_effort=effort)


@dataclass(frozen=True)
class UserConfigSnapshot:
    preferences: UserPreferenceConfig = field(default_factory=UserPreferenceConfig)

    def to_dict(self) -> dict[str, object]:
        return {"preferences": self.preferences.to_dict()}

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> UserConfigSnapshot:
        preferences = payload.get("preferences", {})
        return cls(preferences=UserPreferenceConfig.from_dict(preferences if isinstance(preferences, dict) else {}))


class UserConfigManager:
    """Small global user config store for preferences that should outlive a project."""

    def __init__(self, file_path: Path | None = None) -> None:
        self.file_path = (file_path or default_user_config_path()).resolve()
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self._snapshot = self._load()

    @classmethod
    def default(cls) -> UserConfigManager:
        return cls(default_user_config_path())

    def snapshot(self) -> UserConfigSnapshot:
        return self._snapshot

    def set_default_reasoning_effort(self, effort: str) -> UserPreferenceConfig:
        normalized = str(effort or "").strip().lower()
        if normalized not in VALID_REASONING_EFFORTS:
            raise ValueError("invalid reasoning effort")
        preferences = UserPreferenceConfig(default_reasoning_effort=normalized)
        self._snapshot = UserConfigSnapshot(preferences=preferences)
        self._save()
        return preferences

    def _load(self) -> UserConfigSnapshot:
        if not self.file_path.exists():
            return UserConfigSnapshot()
        try:
            raw = self.file_path.read_text(encoding="utf-8", errors="replace")
            payload = json.loads(raw)
        except (OSError, json.JSONDecodeError):
            return UserConfigSnapshot()
        return UserConfigSnapshot.from_dict(payload if isinstance(payload, dict) else {})

    def _save(self) -> None:
        atomic_write_text(
            self.file_path,
            json.dumps(self._snapshot.to_dict(), ensure_ascii=False, indent=2),
            retries=3,
        )
