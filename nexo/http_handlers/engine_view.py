"""Vista tipada del engine para los handlers HTTP (NX-15).

Los handlers accedian a los atributos del engine con
``getattr(engine, "<attr>", None)``, degradando en silencio si faltaba uno: un
rename del engine reportaria un payload vacio en vez de un contrato roto, y el
``__getattr__ -> Any`` del mixin ocultaba el typo al type-checker.

`EngineView` declara el contrato minimo que los handlers consumen del engine.
`require_engine_attr` es fail-closed: si el engine ESTA presente pero no declara
el atributo esperado, levanta (contrato roto); si el engine es ``None``
(workspace no abierto, estado legitimo) devuelve ``None``.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class EngineView(Protocol):
    """Contrato de presencia de los atributos del engine usados por los handlers.

    Vista de solo lectura: los handlers unicamente LEEN estos miembros (via
    ``require_engine_attr``). Declararlos como propiedades permite que engines
    reales que los exponen como ``@property`` de solo lectura (p. ej.
    ``ChatbotEngine.code_graph``) satisfagan el contrato estructuralmente.
    """

    @property
    def model_registry(self) -> object: ...
    @property
    def tool_registry(self) -> object: ...
    @property
    def model_caller(self) -> object: ...
    @property
    def model_config_manager(self) -> object: ...
    @property
    def patcher(self) -> object: ...
    @property
    def code_graph(self) -> object: ...
    @property
    def settings(self) -> object: ...
    @property
    def agent_runtime(self) -> object: ...


_MISSING = object()


def require_engine_attr(engine: EngineView | None, name: str) -> Any:
    """Devuelve engine.<name> (o None si engine es None). Fail-closed si falta.

    Distingue "atributo ausente" (contrato EngineView roto -> RuntimeError) de
    "atributo presente con valor None" (legitimo -> None). Un engine None
    (workspace cerrado) devuelve None sin error. El tipo de retorno es ``Any``
    (como el getattr previo) para no propagar ``object`` a los payloads tipados.
    """
    if engine is None:
        return None
    value = getattr(engine, name, _MISSING)
    if value is _MISSING:
        raise RuntimeError(f"engine no cumple EngineView: falta el atributo {name!r}")
    return value
