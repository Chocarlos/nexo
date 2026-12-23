"""Traduccion de ReasoningEffort a parametros nativos de cada proveedor.

Paridad de /effort fuera de Anthropic (PJM 0179): el selector deja de ser solo
presupuesto interno del harness y viaja al API cuando el proveedor declara un
parametro de razonamiento. Mapeos verificados contra la documentacion oficial
de cada proveedor el 2026-10-26; re-verificar si un endpoint cambia:

- openai     reasoning_effort (low/medium/high; minimal y none son por modelo)
- xai        reasoning_effort (low/medium/high en modelos grok de razonamiento)
- deepseek   reasoning_effort (low/medium/high)
- moonshot   reasoning_effort (low/medium/high)
- minimax    reasoning_effort (low/medium/high; xhigh/max solo en M3.1-Flash)
- gemini     reasoning_effort via endpoint OpenAI-compat (low/medium/high)
- openrouter reasoning: {"effort": ...} (low/medium/high/xhigh)
- zai        thinking: {"type": "enabled"|"disabled"} (binario, GLM-4.6+)
- qwen       enable_thinking bool (Qwen3 hibridos; los comerciales aceptan
             no-stream, algunas variantes open-source exigen stream=true)
- ollama     think: "low"|"medium"|"high" (o bool; niveles por modelo via
             /api/show)

Fail-closed, igual que anthropic_provider: un proveedor sin entrada en la
tabla (openai_compatible generico, lmstudio, jan, llamacpp) nunca recibe
parametros de razonamiento, y un nivel que el proveedor no declara lanza
NonFallbackProviderError antes de hacer egreso. `none` solo viaja en las
formas con apagado explicito (zai/qwen/ollama); en el resto se omite el
parametro y queda como presupuesto interno, como hace Anthropic.
"""

from __future__ import annotations

from .base import NonFallbackProviderError

FLAT_EFFORT_PROVIDERS: dict[str, frozenset[str]] = {
    "openai": frozenset({"low", "medium", "high"}),
    "xai": frozenset({"low", "medium", "high"}),
    "deepseek": frozenset({"low", "medium", "high"}),
    "moonshot": frozenset({"low", "medium", "high"}),
    "minimax": frozenset({"low", "medium", "high"}),
    "gemini": frozenset({"low", "medium", "high"}),
}
NESTED_EFFORT_PROVIDERS: dict[str, frozenset[str]] = {
    "openrouter": frozenset({"low", "medium", "high", "xhigh"}),
}
# Formas binarias: cualquier nivel declarado enciende; low/none apagan.
TOGGLE_EFFORT_PROVIDERS = frozenset({"zai", "qwen"})
OLLAMA_THINK_LEVELS = frozenset({"low", "medium", "high"})

_SOLAPADOS = frozenset(FLAT_EFFORT_PROVIDERS) & frozenset(NESTED_EFFORT_PROVIDERS)
assert not _SOLAPADOS, "un proveedor no puede ser flat y anidado a la vez"


def _normalizado(reasoning_effort: str) -> str:
    return str(reasoning_effort or "").strip().lower()


def provider_effort_capabilities(provider_name: str) -> tuple[str, ...]:
    """Niveles que el proveedor declara, como capacidades `effort:{nivel}`."""
    nombre = str(provider_name or "").strip().lower()
    if nombre in TOGGLE_EFFORT_PROVIDERS:
        return tuple(f"effort:{nivel}" for nivel in ("low", "medium", "high", "xhigh"))
    declarados = FLAT_EFFORT_PROVIDERS.get(nombre) or NESTED_EFFORT_PROVIDERS.get(nombre)
    return tuple(f"effort:{nivel}" for nivel in sorted(declarados)) if declarados else ()


def _rechazar(provider: str, effort: str) -> NonFallbackProviderError:
    return NonFallbackProviderError(
        f"El proveedor {provider!r} no declara effort:{effort}. "
        "No se envio el parametro nativo ni se hizo egreso; usa un nivel soportado."
    )


def openai_compatible_effort_payload(provider_name: str, reasoning_effort: str) -> dict[str, object] | None:
    """Payload nativo de razonamiento para adaptadores OpenAI-compatibles.

    None = no enviar nada (proveedor sin parametro declarado, o effort vacio).
    Lanza NonFallbackProviderError cuando el proveedor declara parametros pero
    no ese nivel: es la misma regla fail-closed de anthropic_provider.
    """
    nombre = str(provider_name or "").strip().lower()
    effort = _normalizado(reasoning_effort)
    if nombre in TOGGLE_EFFORT_PROVIDERS:
        if not effort:
            return None
        encendido = effort not in {"none", "low"}
        if nombre == "zai":
            return {"thinking": {"type": "enabled" if encendido else "disabled"}}
        return {"enable_thinking": encendido}
    declarados = FLAT_EFFORT_PROVIDERS.get(nombre)
    if declarados is not None:
        if not effort or effort == "none":
            return None
        if effort not in declarados:
            raise _rechazar(nombre, effort)
        return {"reasoning_effort": effort}
    declarados = NESTED_EFFORT_PROVIDERS.get(nombre)
    if declarados is not None:
        if not effort or effort == "none":
            return None
        if effort not in declarados:
            raise _rechazar(nombre, effort)
        return {"reasoning": {"effort": effort}}
    return None


def ollama_effort_payload(reasoning_effort: str) -> dict[str, object] | None:
    """Payload `think` nativo de Ollama; None = no enviar nada.

    xhigh no existe en Ollama y se rechaza igual que un nivel no declarado.
    none apaga el razonamiento (think=false), low usa el nivel bajo real.
    """
    effort = _normalizado(reasoning_effort)
    if not effort:
        return None
    if effort == "none":
        return {"think": False}
    if effort not in OLLAMA_THINK_LEVELS:
        raise _rechazar("ollama", effort)
    return {"think": effort}
