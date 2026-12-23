"""Deteccion explicita de extras opcionales instalados."""

from __future__ import annotations

from typing import Protocol


class _VerifiableManager(Protocol):
    def verify(self, extra_id: str) -> object: ...


class OptionalExtraUnavailable(RuntimeError):
    """Una capacidad opcional no esta instalada o su integridad fallo."""


def require_extra(manager: _VerifiableManager, extra_id: str) -> object:
    try:
        return manager.verify(extra_id)
    except KeyError:
        raise OptionalExtraUnavailable(
            f"Extra no instalado; instala el extra {extra_id} con: nexo extras install <ZIP>"
        ) from None
