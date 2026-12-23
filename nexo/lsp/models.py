from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class LspDiagnostic:
    path: str
    line: int | None
    column: int | None
    severity: str  # error | warning | information | hint
    code: str | None
    message: str
    source: str

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "source": self.source,
        }


@dataclass(frozen=True)
class ServerStatus:
    language: str
    server: str
    available: bool
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "language": self.language,
            "server": self.server,
            "available": self.available,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class LspCapabilityReport:
    available: bool
    languages: tuple[str, ...]
    servers: tuple[ServerStatus, ...]
    fallback_reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "available": self.available,
            "languages": list(self.languages),
            "servers": [server.to_dict() for server in self.servers],
            "fallback_reason": self.fallback_reason,
        }


@dataclass(frozen=True)
class SymbolLocation:
    path: str
    line: int
    column: int
    name: str = ""
    kind: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "name": self.name,
            "kind": self.kind,
        }


@dataclass(frozen=True)
class LspQueryResult:
    """Generic result wrapper so callers can always inspect availability.

    A query never raises for "no server"; it returns ``available=False`` with
    a reason and an empty payload so the runtime can fall back textually.
    """

    available: bool
    kind: str
    payload: tuple = field(default_factory=tuple)
    fallback_reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "available": self.available,
            "kind": self.kind,
            "payload": [item.to_dict() if hasattr(item, "to_dict") else item for item in self.payload],
            "fallback_reason": self.fallback_reason,
        }
