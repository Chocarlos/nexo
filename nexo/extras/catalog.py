"""Catalogo local de capacidades opcionales distribuidas por separado."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExtraCatalogEntry:
    extra_id: str
    name: str
    description: str
    approximate_size: str
    platforms: tuple[str, ...]
    integrity: str
    installation: str


EXTRA_CATALOG = (
    ExtraCatalogEntry(
        "document-conversion",
        "Conversion documental",
        "LibreOffice fijado para convertir documentos Office heredados localmente.",
        "~365 MB",
        ("windows", "macos", "linux"),
        "SHA-256 del archivo y verificacion del arbol instalado",
        "nexo extras install <ZIP firmado del extra>",
    ),
    ExtraCatalogEntry(
        "universal-extraction",
        "Extraccion universal",
        "Backends opcionales para OCR, audio, formatos cientificos y multimedia.",
        "~484 MB",
        ("windows", "macos", "linux"),
        "SHA-256 del archivo y verificacion del arbol instalado",
        "nexo extras install <ZIP firmado del extra>",
    ),
)


def catalog_entry(extra_id: str) -> ExtraCatalogEntry | None:
    return next((entry for entry in EXTRA_CATALOG if entry.extra_id == extra_id), None)
