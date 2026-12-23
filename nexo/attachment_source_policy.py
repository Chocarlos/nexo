"""Policy for staging files selected through the terminal."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from nexo.attachment_crypto import SEALED_PAYLOAD_MAGIC
from nexo.risk_policy import ProjectRiskPolicy


class AttachmentSource(str, Enum):
    PICKER = "picker"
    DROP = "drop"
    CLIPBOARD = "clipboard"


@dataclass(frozen=True)
class AttachmentStageItem:
    """One authorized picker/drop/clipboard item in an atomic staging batch."""

    source_path: Path | str
    source: AttachmentSource | str
    display_name: str | None = None
    mime_type: str | None = None


class AttachmentSourceRejected(RuntimeError):
    """A restricted attachment source failed a policy check."""

    PUBLIC_REASONS = {
        "no_scope": "La conversacion no tiene directorios autorizados para adjuntar",
        "outside": "Ruta fuera de los directorios autorizados de la conversacion",
        "sensitive": "No se puede adjuntar un archivo sensible",
        "encrypted": "No se puede adjuntar un contenedor cifrado de Nexo",
    }

    @property
    def public_reason(self) -> str:
        return self.PUBLIC_REASONS.get(str(self), "Origen de adjunto no autorizado")


def _check_attachment_path(requested: Path, canonical: Path, roots: tuple[Path, ...]) -> None:
    if not roots:
        raise AttachmentSourceRejected("no_scope")
    relative = tuple(canonical.relative_to(root) for root in roots if canonical.is_relative_to(root))
    if not relative:
        raise AttachmentSourceRejected("outside")
    if ProjectRiskPolicy.is_sensitive_path(requested.name) or any(
        ProjectRiskPolicy.is_sensitive_path(path.as_posix()) for path in relative
    ):
        raise AttachmentSourceRejected("sensitive")


def resolve_attachment_source(requested: Path, roots: tuple[Path, ...] | None) -> Path:
    if roots is not None:
        _check_attachment_path(requested, Path(os.path.abspath(requested)), roots)
    canonical = requested.resolve(strict=True)
    if roots is not None:
        _check_attachment_path(requested, canonical, roots)
    return canonical


def check_attachment_fd(fd: int, requested: Path, canonical: Path) -> None:
    if requested.resolve(strict=True) != canonical:
        raise AttachmentSourceRejected("outside")
    if os.read(fd, len(SEALED_PAYLOAD_MAGIC)) == SEALED_PAYLOAD_MAGIC:
        raise AttachmentSourceRejected("encrypted")
    os.lseek(fd, 0, os.SEEK_SET)
