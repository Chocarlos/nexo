"""Typed validation profiles derived from turn intent and project artifacts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

LANGUAGE_BY_EXTENSION = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "react-typescript",
    ".js": "javascript",
    ".jsx": "react-javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".cs": "csharp",
    ".c": "c",
    ".h": "c-cpp",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".swift": "swift",
    ".rb": "ruby",
    ".php": "php",
    ".html": "html",
    ".css": "css",
    ".scss": "css",
    ".vue": "vue",
    ".svelte": "svelte",
    ".sql": "sql",
    ".sh": "shell",
    ".ps1": "powershell",
    ".json": "json",
    ".jsonc": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".xml": "xml",
    ".md": "markdown",
    ".txt": "text",
}
EVIDENCE_EXTENSIONS = tuple(sorted({extension[1:] for extension in LANGUAGE_BY_EXTENSION}, key=len, reverse=True))
_EVIDENCE_SUFFIXES = "|".join(re.escape(value) for value in EVIDENCE_EXTENSIONS)
EVIDENCE_PATH_RE = re.compile(rf"[\w@./\\-]+\.(?:{_EVIDENCE_SUFFIXES})(?::\d+)?", re.IGNORECASE)


class ValidationRequirement(str, Enum):
    VERIFICATION = "verification"
    DOCUMENTATION = "documentation"
    ACCESSIBILITY = "accessibility"
    SECURITY = "security"
    PERFORMANCE = "performance"
    PLATFORMS = "platforms"


class ValidationTaskKind(str, Enum):
    ANSWER = "answer"
    CHANGE = "change"
    FIX = "fix"
    REVIEW = "review"


@dataclass(frozen=True)
class IntentRequirement:
    key: ValidationRequirement
    label: str
    response_markers: tuple[str, ...]


_REQUIREMENT_DETAILS = {
    ValidationRequirement.VERIFICATION: IntentRequirement(
        ValidationRequirement.VERIFICATION,
        "verificacion solicitada",
        ("test", "prueba", "valid", "verific", "comando"),
    ),
    ValidationRequirement.DOCUMENTATION: IntentRequirement(
        ValidationRequirement.DOCUMENTATION,
        "documentacion solicitada",
        ("document", "readme", "guia", "manual"),
    ),
    ValidationRequirement.ACCESSIBILITY: IntentRequirement(
        ValidationRequirement.ACCESSIBILITY,
        "accesibilidad solicitada",
        ("accesib", "wcag", "axe", "teclado", "foco"),
    ),
    ValidationRequirement.SECURITY: IntentRequirement(
        ValidationRequirement.SECURITY,
        "seguridad solicitada",
        ("seguridad", "security", "riesgo", "amenaza", "vulnerab"),
    ),
    ValidationRequirement.PERFORMANCE: IntentRequirement(
        ValidationRequirement.PERFORMANCE,
        "rendimiento solicitado",
        ("rendimiento", "performance", "latencia", "memoria", "perfil"),
    ),
    ValidationRequirement.PLATFORMS: IntentRequirement(
        ValidationRequirement.PLATFORMS,
        "paridad de plataformas solicitada",
        ("windows", "macos", "linux", "plataforma"),
    ),
}

_REQUIREMENT_BY_ACTION = {
    "run_tests": ValidationRequirement.VERIFICATION,
    "verify_patch": ValidationRequirement.VERIFICATION,
    "document": ValidationRequirement.DOCUMENTATION,
    "validate_accessibility": ValidationRequirement.ACCESSIBILITY,
    "audit_security": ValidationRequirement.SECURITY,
    "profile_performance": ValidationRequirement.PERFORMANCE,
    "validate_platforms": ValidationRequirement.PLATFORMS,
}


@dataclass(frozen=True)
class TurnIntent:
    task_kind: ValidationTaskKind
    requirements: tuple[IntentRequirement, ...]
    expected_actions: tuple[str, ...] = ()

    @classmethod
    def derive(
        cls,
        *,
        effective_mode: str,
        route_reason: str,
        expects_patch: bool,
        expected_actions: tuple[str, ...],
    ) -> TurnIntent:
        if effective_mode == "revision" or route_reason == "revision_tecnica":
            task_kind = ValidationTaskKind.REVIEW
        elif route_reason in {"fix_request", "stack_trace_o_error"}:
            task_kind = ValidationTaskKind.FIX
        elif expects_patch:
            task_kind = ValidationTaskKind.CHANGE
        else:
            task_kind = ValidationTaskKind.ANSWER
        requirements = tuple(
            _REQUIREMENT_DETAILS[requirement]
            for requirement in dict.fromkeys(
                _REQUIREMENT_BY_ACTION[action] for action in expected_actions if action in _REQUIREMENT_BY_ACTION
            )
        )
        return cls(
            task_kind=task_kind,
            requirements=requirements,
            expected_actions=tuple(dict.fromkeys(expected_actions)),
        )

    @property
    def requests_generation(self) -> bool:
        return any(action in self.expected_actions for action in ("propose_patch", "apply_patch"))


@dataclass(frozen=True)
class ValidationProfile:
    intent: TurnIntent
    languages: tuple[str, ...]
    artifact_paths: tuple[str, ...]
    requires_patch: bool
    requires_review_structure: bool
    requires_file_evidence: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "task_kind": self.intent.task_kind.value,
            "expected_actions": list(self.intent.expected_actions),
            "artifact_paths": list(self.artifact_paths),
        }

    @classmethod
    def from_dict(cls, payload: object) -> ValidationProfile:
        if not isinstance(payload, dict) or set(payload) != {"task_kind", "expected_actions", "artifact_paths"}:
            raise ValueError("Perfil de validacion invalido")
        kind = ValidationTaskKind(payload["task_kind"])
        actions, paths = payload["expected_actions"], payload["artifact_paths"]
        if not all(
            isinstance(items, list) and all(isinstance(item, str) for item in items) for items in (actions, paths)
        ):
            raise ValueError("Listas del perfil de validacion invalidas")
        return cls.derive(
            effective_mode="revision" if kind is ValidationTaskKind.REVIEW else "conversacion",
            route_reason="fix_request" if kind is ValidationTaskKind.FIX else "",
            expects_patch=kind in {ValidationTaskKind.CHANGE, ValidationTaskKind.FIX},
            expected_actions=tuple(actions),
            artifact_paths=tuple(paths),
        )

    @classmethod
    def derive(
        cls,
        *,
        effective_mode: str,
        route_reason: str,
        expects_patch: bool,
        expected_actions: tuple[str, ...],
        artifact_paths: tuple[str, ...],
    ) -> ValidationProfile:
        normalized_paths = tuple(dict.fromkeys(path.replace("\\", "/") for path in artifact_paths if path.strip()))
        languages = tuple(
            dict.fromkeys(
                LANGUAGE_BY_EXTENSION.get(PurePosixPath(path.casefold()).suffix, "unknown") for path in normalized_paths
            )
        )
        intent = TurnIntent.derive(
            effective_mode=effective_mode,
            route_reason=route_reason,
            expects_patch=expects_patch,
            expected_actions=expected_actions,
        )
        return cls(
            intent=intent,
            languages=languages,
            artifact_paths=normalized_paths,
            requires_patch=intent.task_kind is ValidationTaskKind.FIX,
            requires_review_structure=intent.task_kind is ValidationTaskKind.REVIEW,
            requires_file_evidence=intent.task_kind is ValidationTaskKind.REVIEW and bool(normalized_paths),
        )

    def coverage_issues(self, response: str) -> tuple[str, ...]:
        lowered = response.casefold()
        missing = [
            requirement.label
            for requirement in self.intent.requirements
            if not any(marker in lowered for marker in requirement.response_markers)
        ]
        if not missing:
            return ()
        return ("La respuesta no cubre: " + ", ".join(missing) + ".",)


def extract_evidence_paths(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for item in EVIDENCE_PATH_RE.findall(text):
        seen[item.rsplit(":", 1)[0] if re.search(r":\d+$", item) else item] = None
    return list(seen)
