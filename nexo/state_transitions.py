"""Algoritmo ÚNICO de validación de transiciones de estado.

Antes existían dos implementaciones casi idénticas del mismo algoritmo:
`jobs.can_transition` (ciclo de vida de ejecución) y
`mission_state.can_transition_unified` (capa unificada de misión). Ambas
comparten la regla "cancelar desde cualquier estado activo siempre es válido,
el resto se valida contra una tabla". Esta función centraliza ese mecanismo;
cada capa conserva su propio vocabulario/tabla y solo parametriza las
diferencias (idempotencia self→self), de modo que el comportamiento es idéntico
pero la lógica vive en un solo sitio.
"""

from __future__ import annotations

from collections.abc import Mapping, Set

CANCELLED_STATUS = "cancelled"


def transition_allowed(
    from_status: str,
    to_status: str,
    *,
    transitions: Mapping[str, Set[str]],
    active_statuses: Set[str],
    allow_self: bool = False,
    cancel_status: str = CANCELLED_STATUS,
) -> bool:
    """¿Es válida la transición ``from_status`` → ``to_status``?

    Reglas:
    - ``allow_self`` habilita la transición a sí mismo (idempotencia). Lo usa la
      capa unificada de misión; NO los jobs (allow_self=False preserva su semántica).
    - una transición a ``cancel_status`` desde cualquier estado en ``active_statuses``
      siempre es válida.
    - el resto se valida contra la tabla ``transitions``.

    Precondición (igual que antes): ``from_status`` debe estar normalizado y ser
    una clave de ``transitions`` (los callers normalizan antes de delegar).
    """
    if allow_self and from_status == to_status:
        return True
    if to_status == cancel_status and from_status in active_statuses:
        return True
    return to_status in transitions[from_status]
