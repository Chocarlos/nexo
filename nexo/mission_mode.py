from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class MissionMode(str, Enum):
    EXPLORE = "EXPLORE"
    PLAN = "PLAN"
    BUILD = "BUILD"
    REVIEW = "REVIEW"
    DEBUG = "DEBUG"
    AUTONOMOUS = "AUTONOMOUS"

    @classmethod
    def from_value(cls, raw_value: object) -> MissionMode:
        normalized = str(raw_value or "").strip().upper()
        for mode in cls:
            if mode.value == normalized:
                return mode
        raise ValueError(f"MissionMode invalido: {raw_value!r}")


@dataclass(frozen=True)
class MissionModeProfile:
    mode: MissionMode
    sequence: tuple[MissionMode, ...]
    workflow_phases: tuple[str, ...]
    permissions: tuple[str, ...]
    file_changes_enabled: bool
    approval_required_for_sensitive: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "sequence": [item.value for item in self.sequence],
            "workflow_phases": list(self.workflow_phases),
            "permissions": list(self.permissions),
            "file_changes_enabled": self.file_changes_enabled,
            "approval_required_for_sensitive": self.approval_required_for_sensitive,
        }


def mode_profile_for_objective(
    objective: str,
    *,
    mode_hint: str = "",
    autonomous: bool = False,
    expected_actions: tuple[str, ...] = (),
) -> MissionModeProfile:
    mode = infer_mission_mode(
        objective,
        mode_hint=mode_hint,
        autonomous=autonomous,
        expected_actions=expected_actions,
    )
    if mode == MissionMode.AUTONOMOUS:
        lowered = objective.lower()
        if any(token in lowered for token in ("bug", "error", "traceback", "corrige", "arregla", "fix")):
            sequence = (MissionMode.EXPLORE, MissionMode.DEBUG, MissionMode.PLAN, MissionMode.BUILD)
            phases = ("EXPLORE", "DEBUG", "PLAN", "BUILD", "VALIDATE", "REPAIR", "REPORT")
        elif any(token in lowered for token in ("revisa", "audita", "riesgo", "review")):
            sequence = (MissionMode.EXPLORE, MissionMode.REVIEW, MissionMode.PLAN)
            phases = ("EXPLORE", "REVIEW", "PLAN", "REPORT")
        else:
            sequence = (MissionMode.EXPLORE, MissionMode.PLAN, MissionMode.BUILD)
            phases = ("EXPLORE", "PLAN", "BUILD", "VALIDATE", "REPORT")
        return MissionModeProfile(
            mode=mode,
            sequence=sequence,
            workflow_phases=phases,
            permissions=("lectura", "patch seguro", "tests locales", "reporte"),
            file_changes_enabled=True,
        )
    if mode == MissionMode.EXPLORE:
        return MissionModeProfile(mode, (mode,), ("EXPLORE", "REPORT"), ("lectura", "busqueda", "explicacion"), False)
    if mode == MissionMode.PLAN:
        return MissionModeProfile(
            mode, (MissionMode.EXPLORE, mode), ("EXPLORE", "PLAN", "REPORT"), ("lectura", "plan", "riesgos"), False
        )
    if mode == MissionMode.REVIEW:
        return MissionModeProfile(
            mode,
            (MissionMode.EXPLORE, mode),
            ("EXPLORE", "REVIEW", "REPORT"),
            ("lectura", "analisis", "reporte"),
            False,
        )
    if mode == MissionMode.DEBUG:
        changes = any(action in expected_actions for action in ("propose_patch", "apply_patch", "run_tests"))
        sequence = (
            (MissionMode.EXPLORE, MissionMode.DEBUG, MissionMode.PLAN, MissionMode.BUILD)
            if changes
            else (MissionMode.EXPLORE, MissionMode.DEBUG)
        )
        phases = (
            ("EXPLORE", "DEBUG", "PLAN", "BUILD", "VALIDATE", "REPORT") if changes else ("EXPLORE", "DEBUG", "REPORT")
        )
        return MissionModeProfile(
            mode=mode,
            sequence=sequence,
            workflow_phases=phases,
            permissions=("lectura", "diagnostico", "patch seguro" if changes else "propuesta"),
            file_changes_enabled=changes,
        )
    return MissionModeProfile(
        mode=MissionMode.BUILD,
        sequence=(MissionMode.EXPLORE, MissionMode.PLAN, MissionMode.BUILD),
        workflow_phases=("EXPLORE", "PLAN", "BUILD", "VALIDATE", "REPORT"),
        permissions=("lectura", "patch seguro", "tests locales"),
        file_changes_enabled=True,
    )


def infer_mission_mode(
    objective: str,
    *,
    mode_hint: str = "",
    autonomous: bool = False,
    expected_actions: tuple[str, ...] = (),
) -> MissionMode:
    if autonomous:
        return MissionMode.AUTONOMOUS
    lowered = objective.lower()
    normalized_hint = mode_hint.strip().lower()
    if normalized_hint in {"review", "revision", "revisión"}:
        return MissionMode.REVIEW
    if normalized_hint in {"debug", "depuracion", "depuración"}:
        return MissionMode.DEBUG
    if normalized_hint in {"explore", "explicacion", "explicación"}:
        return MissionMode.EXPLORE
    if normalized_hint in {"build", "patch"}:
        return MissionMode.BUILD
    if normalized_hint in {"programacion", "programación"}:
        return MissionMode.BUILD if expected_actions else MissionMode.PLAN
    if normalized_hint == "plan":
        return MissionMode.PLAN
    if any(token in lowered for token in ("solo lee", "explora", "explica", "busca", "indexa")):
        return MissionMode.EXPLORE
    if any(token in lowered for token in ("plan", "estrategia", "disena", "diseña", "sin tocar archivos")):
        return MissionMode.PLAN
    if any(token in lowered for token in ("revisa", "review", "audita", "riesgo", "deuda")):
        return MissionMode.REVIEW
    if any(token in lowered for token in ("debug", "traceback", "error", "bug", "corrige", "arregla", "fix")):
        return MissionMode.DEBUG
    if any(action in expected_actions for action in ("propose_patch", "apply_patch")):
        return MissionMode.BUILD
    if any(token in lowered for token in ("crea", "implementa", "modifica", "aplica", "build")):
        return MissionMode.BUILD
    return MissionMode.EXPLORE


def mission_mode_from_artifacts(artifacts: dict[str, object] | None) -> str:
    if not isinstance(artifacts, dict):
        return ""
    raw = artifacts.get("mission_mode")
    if isinstance(raw, str):
        return raw
    profile = artifacts.get("mission_mode_profile")
    if isinstance(profile, dict):
        return str(profile.get("mode", ""))
    return ""
