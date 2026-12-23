from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from nexo.data_paths import workspace_data_dir


class SkillStateStore:
    """Small atomic workspace-local store for explicit Skill enablement."""

    def __init__(self, workspace_path: Path) -> None:
        self.workspace_path = Path(workspace_path).resolve()
        self.path = workspace_data_dir(self.workspace_path) / "skills_state.json"

    def enabled(self, skill_id: str, *, source: str = "builtin") -> bool:
        if source == "builtin":
            default = True
        else:
            default = False
        state = self._read()
        value = state.get(skill_id)
        return bool(value) if isinstance(value, bool) else default

    def set_enabled(self, skill_id: str, enabled: bool) -> None:
        if not skill_id or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for char in skill_id):
            raise ValueError("id de Skill invalido")
        state = self._read()
        state[skill_id] = bool(enabled)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix="skills-state-", suffix=".json", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(state, handle, ensure_ascii=True, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                pass

    def _read(self) -> dict[str, bool]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict):
            return {}
        return {str(key): value for key, value in payload.items() if isinstance(value, bool)}
