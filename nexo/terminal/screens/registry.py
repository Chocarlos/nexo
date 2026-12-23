"""Registro extensible y descubrimiento de modulos de secciones."""

from __future__ import annotations

import importlib
import pkgutil
from typing import TypeVar

from nexo.terminal.screens.base import TerminalSection

_Section = TypeVar("_Section", bound=TerminalSection)

_SECTIONS: dict[str, type[TerminalSection]] = {}


def registrar_pantalla(section: type[_Section]) -> type[_Section]:
    """Decorador. Una implementacion real sustituye el marcador del mismo id."""
    if not section.section_id.isidentifier() or not 1 <= section.navigation_number <= 9:
        raise ValueError("Id o numero de navegacion invalido")
    previous = _SECTIONS.get(section.section_id)
    if previous is section:
        return section
    if previous is not None:
        if section.navigation_number != previous.navigation_number:
            raise ValueError("La seccion debe conservar su numero")
        if section.placeholder and not previous.placeholder:
            return section
        if not previous.placeholder or section.placeholder:
            raise ValueError(f"Seccion duplicada: {section.section_id}")
    if any(
        item.navigation_number == section.navigation_number and key != section.section_id
        for key, item in _SECTIONS.items()
    ):
        raise ValueError("Numero de navegacion duplicado")
    _SECTIONS[section.section_id] = section
    return section


def registered_sections() -> tuple[type[TerminalSection], ...]:
    """Importa modulos del paquete. Anadir un archivo basta para registrarlo."""
    from nexo.terminal import screens

    for module in sorted(pkgutil.iter_modules(screens.__path__), key=lambda item: item.name):
        if not module.name.startswith("_"):
            importlib.import_module(f"{screens.__name__}.{module.name}")
    return tuple(sorted(_SECTIONS.values(), key=lambda item: item.navigation_number))
