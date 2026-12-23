"""Strict validation helpers for untrusted action payloads."""

from __future__ import annotations

from collections.abc import Mapping


def require_bool(value: object, *, field: str) -> bool:
    """Return a boolean only when the input is exactly bool."""

    if type(value) is not bool:
        raise ValueError(f"{field} debe ser booleano")
    return value


def optional_bool(payload: Mapping[str, object], field: str, *, default: bool = False) -> bool:
    """Validate an optional boolean field from an external mapping."""

    if field not in payload:
        return default
    return require_bool(payload[field], field=field)
