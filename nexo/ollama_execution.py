"""Resolve the Ollama context option once for either chat transport."""

from __future__ import annotations


def _positive_context(value: object) -> int:
    return value if type(value) is int and value > 0 else 0


def resolve_ollama_advanced(
    advanced: dict[str, object], profile_context: int, default_context: int, *, backend_context: int = 0
) -> tuple[dict[str, object], str]:
    resolved = dict(advanced)
    explicit = _positive_context(resolved.pop("num_ctx", None))
    if isinstance(options := resolved.get("options"), dict):
        nested = dict(options)
        nested_context = _positive_context(nested.pop("num_ctx", None))
        explicit = explicit or nested_context
        resolved["options"] = nested
    requested = explicit or _positive_context(profile_context) or _positive_context(default_context)
    backend_limit = _positive_context(backend_context)
    if backend_limit and requested > backend_limit:
        resolved["num_ctx"] = backend_limit
        return (
            resolved,
            f"Ollama: num_ctx ajustado de {requested} a {backend_limit} por el limite anunciado por el modelo.",
        )
    if requested:
        resolved["num_ctx"] = requested
    return resolved, ""
