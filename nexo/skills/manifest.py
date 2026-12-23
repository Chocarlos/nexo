from __future__ import annotations

import platform
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

SUPPORTED_SKILL_API_VERSIONS = frozenset({"1", "1.0", "1.0.0"})
SUPPORTED_TRUST_LEVELS = frozenset({"declarative", "adapter"})
SUPPORTED_SCOPES = frozenset({"workspace", "conversation", "global"})
SUPPORTED_TOOL_SCOPES = frozenset({"read", "write", "network"})
SUPPORTED_PLATFORMS = frozenset({"windows", "macos", "linux", "any"})
SUPPORTED_ARCHITECTURES = frozenset({"x64", "arm64", "any"})
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _clean_tuple(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else ()
    if not isinstance(value, (list, tuple)):
        raise ValueError("el campo debe ser una lista de strings")
    return tuple(str(item).strip() for item in value if str(item).strip())


def _safe_relative_path(value: str, field_name: str) -> str:
    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (
        not value
        or path.is_absolute()
        or ".." in path.parts
        or ":" in value
        or any(part in {"", "."} for part in normalized.split("/"))
    ):
        raise ValueError(f"{field_name} debe ser una ruta relativa segura")
    return path.as_posix()


def _clean_mapping(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("el campo debe ser un objeto")
    return {str(key).strip(): str(item).strip().lower() for key, item in value.items() if str(key).strip()}


@dataclass(frozen=True)
class SkillManifest:
    """Portable contract for an instruction-first Nexo skill."""

    skill_id: str
    name: str
    version: str
    api_version: str
    description: str
    instructions: str = "SKILL.md"
    tools: tuple[str, ...] = ()
    resources: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    allowed_modes: tuple[str, ...] = ("ANY",)
    output_contract: str = "report"
    trust_level: str = "declarative"
    scope: str = "workspace"
    platforms: tuple[str, ...] = ("any",)
    architectures: tuple[str, ...] = ("any",)
    tool_scopes: dict[str, str] | None = None

    @classmethod
    def from_object(cls, payload: object) -> SkillManifest:
        if not isinstance(payload, dict):
            raise ValueError("manifest.json debe contener un objeto JSON")
        skill_id = str(payload.get("id", payload.get("skill_id", ""))).strip()
        manifest = cls(
            skill_id=skill_id,
            name=str(payload.get("name", "")).strip(),
            version=str(payload.get("version", "")).strip(),
            api_version=str(payload.get("api_version", "1")).strip() or "1",
            description=str(payload.get("description", "")).strip(),
            instructions=str(payload.get("instructions", "SKILL.md")).strip() or "SKILL.md",
            tools=_clean_tuple(payload.get("tools")),
            resources=_clean_tuple(payload.get("resources")),
            requires=_clean_tuple(payload.get("requires")),
            tags=_clean_tuple(payload.get("tags")),
            allowed_modes=_clean_tuple(payload.get("allowed_modes")) or ("ANY",),
            output_contract=str(payload.get("output_contract", "report")).strip() or "report",
            trust_level=str(payload.get("trust_level", "declarative")).strip() or "declarative",
            scope=str(payload.get("scope", "workspace")).strip().lower() or "workspace",
            platforms=tuple(item.lower() for item in (_clean_tuple(payload.get("platforms")) or ("any",))),
            architectures=tuple(item.lower() for item in (_clean_tuple(payload.get("architectures")) or ("any",))),
            tool_scopes=_clean_mapping(payload.get("tool_scopes")),
        )
        manifest.validate()
        return manifest

    def validate(self) -> None:
        if not _ID_RE.fullmatch(self.skill_id):
            raise ValueError("id de Skill invalido")
        for field_name, value in (
            ("name", self.name),
            ("version", self.version),
            ("description", self.description),
        ):
            if not value:
                raise ValueError(f"manifest incompleto: falta {field_name}")
        if self.api_version not in SUPPORTED_SKILL_API_VERSIONS:
            raise ValueError("api_version de Skill incompatible")
        if self.trust_level not in SUPPORTED_TRUST_LEVELS:
            raise ValueError("trust_level de Skill incompatible")
        if self.scope not in SUPPORTED_SCOPES:
            raise ValueError("scope de Skill incompatible")
        if not set(self.platforms).issubset(SUPPORTED_PLATFORMS) or not self.platforms:
            raise ValueError("platforms de Skill incompatibles")
        if not set(self.architectures).issubset(SUPPORTED_ARCHITECTURES) or not self.architectures:
            raise ValueError("architectures de Skill incompatibles")
        if self.output_contract not in {"report", "patch", "review", "artifact"}:
            raise ValueError("output_contract de Skill incompatible")
        _safe_relative_path(self.instructions, "instructions")
        for field_name, values in (("resources", self.resources),):
            for value in values:
                _safe_relative_path(value, field_name)
        if len(self.tags) > 16 or any(len(tag) > 64 or not tag for tag in self.tags):
            raise ValueError("tags de Skill fuera de limite")
        for tool in self.tools:
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", tool):
                raise ValueError("nombre de tool de Skill invalido")
        for tool, scope in (self.tool_scopes or {}).items():
            if tool not in self.tools:
                raise ValueError("tool_scopes declara una tool no declarada")
            if scope not in SUPPORTED_TOOL_SCOPES:
                raise ValueError("scope de tool de Skill incompatible")
        if not self.allowed_modes:
            raise ValueError("allowed_modes no puede estar vacio")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.skill_id,
            "name": self.name,
            "version": self.version,
            "api_version": self.api_version,
            "description": self.description,
            "instructions": self.instructions,
            "tools": list(self.tools),
            "resources": list(self.resources),
            "requires": list(self.requires),
            "tags": list(self.tags),
            "allowed_modes": list(self.allowed_modes),
            "output_contract": self.output_contract,
            "trust_level": self.trust_level,
            "scope": self.scope,
            "platforms": list(self.platforms),
            "architectures": list(self.architectures),
            "tool_scopes": dict(self.tool_scopes or {}),
        }

    def compatible(self) -> bool:
        host_platform = platform.system().lower()
        host_platform = {"darwin": "macos", "windows": "windows"}.get(host_platform, host_platform)
        host_architecture = platform.machine().lower()
        host_architecture = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(
            host_architecture, host_architecture
        )
        return (host_platform in self.platforms or "any" in self.platforms) and (
            host_architecture in self.architectures or "any" in self.architectures
        )
