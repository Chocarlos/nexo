"""Tokens de confirmacion estricta (confirm_strict).

Contrato de seguridad: el ``confirmation_token`` es una *prueba de presencia
humana*, no un secreto criptografico. Es deliberadamente legible (p.ej.
``"git push"``, ``"pip install"``) para que el operador lo teclee de forma
consciente y no atraviese una accion irreversible por inercia. NO esta disenado
para resistir a un atacante que ya posee el token HTTP de la sesion y puede leer
el job en disco; esa frontera la dan el binding a loopback y el Bearer token de
la API, no este valor. El token es por-operacion (cada subcomando git/pip/npm
tiene el suyo), de modo que aprobar una operacion no aprueba otra distinta.
"""

from __future__ import annotations

from nexo.input_normalization import strip_input_prefix_markers


def normalize_confirmation_token(value: object) -> str:
    return " ".join(strip_input_prefix_markers(value).split()).casefold()


def matches_strict_token(provided: object, expected: object) -> bool:
    """Return True only when a human-provided token matches a strict token.

    Empty expected tokens never match: a boolean approval must not satisfy a
    confirm_strict gate by accident.
    """

    normalized_expected = normalize_confirmation_token(expected)
    return bool(normalized_expected) and normalize_confirmation_token(provided) == normalized_expected


def strict_token_from_payload(payload: dict[str, object] | None) -> str:
    if not isinstance(payload, dict):
        return ""
    token = payload.get("confirmation_token", payload.get("strict_token", ""))
    return str(token or "")
