from __future__ import annotations

from dataclasses import dataclass

SUPPORTED_PLUGIN_API_VERSIONS = frozenset({"1", "1.0", "1.0.0"})


@dataclass(frozen=True)
class PluginManifest:
    name: str
    version: str
    description: str
    author: str
    commands: tuple[str, ...]
    requires: tuple[str, ...] = ()
    api_version: str = "1"
    entry_point: str = ""

    @classmethod
    def from_object(cls, payload: object) -> PluginManifest:
        if isinstance(payload, cls):
            manifest = payload
        elif isinstance(payload, dict):
            manifest = cls(
                name=str(payload.get("name", "")).strip(),
                version=str(payload.get("version", "")).strip(),
                description=str(payload.get("description", "")).strip(),
                author=str(payload.get("author", "")).strip(),
                commands=tuple(str(item).strip() for item in payload.get("commands", []) or []),
                requires=tuple(str(item).strip() for item in payload.get("requires", []) or []),
                api_version=str(payload.get("api_version", payload.get("plugin_api_version", "1"))).strip() or "1",
                entry_point=str(payload.get("entry_point", "")).strip(),
            )
        else:
            raise ValueError("MANIFEST debe ser dict o PluginManifest.")
        manifest.validate()
        return manifest

    def validate(self) -> None:
        missing = [
            field_name
            for field_name, value in [
                ("name", self.name),
                ("version", self.version),
                ("description", self.description),
                ("author", self.author),
            ]
            if not str(value).strip()
        ]
        if missing:
            raise ValueError("MANIFEST incompleto: faltan " + ", ".join(missing) + ".")
        commands = tuple(item for item in self.commands if item)
        if not commands:
            raise ValueError("MANIFEST invalido: commands debe incluir al menos un comando.")
        if self.api_version not in SUPPORTED_PLUGIN_API_VERSIONS:
            raise ValueError("MANIFEST invalido: api_version incompatible.")
        if self.entry_point and not self.entry_point.isidentifier():
            raise ValueError("MANIFEST invalido: entry_point debe ser un identificador Python.")

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "author": self.author,
            "commands": list(self.commands),
            "requires": list(self.requires),
            "api_version": self.api_version,
            "entry_point": self.entry_point,
        }
