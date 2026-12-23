"""Coordinador del ciclo de turno de ChatbotEngine.

Extrae la orquestacion del turno fuera del engine: el engine queda como
contenedor de servicios + fachada, y TurnCoordinator concentra la logica de
turno (procesamiento e interaccion con el runtime). Compone los dos mixins
historicos sin reescribir sus cuerpos: cada `self.<servicio>`/`self.<estado>`
de los mixins resuelve por proxy contra el engine (lectura via __getattr__,
escritura via __setattr__), y los metodos propios resuelven por MRO.

El engine delega a este coordinador solo los nombres de TURN_METHODS, evitando
una recursion infinita entre ambos __getattr__ para atributos inexistentes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from nexo.core_runtime_support import CoreRuntimeSupportMixin
from nexo.core_turns import CoreTurnProcessingMixin

if TYPE_CHECKING:
    from nexo.core import ChatbotEngine

# Nombres de metodos que viven en el coordinador (ambos mixins). El engine los
# delega aqui; cualquier otro atributo es estado/servicio del engine.
TURN_METHODS: frozenset[str] = frozenset(
    name
    for name in (vars(CoreTurnProcessingMixin).keys() | vars(CoreRuntimeSupportMixin).keys())
    if not name.startswith("__")
)


class TurnCoordinator(CoreTurnProcessingMixin, CoreRuntimeSupportMixin):
    """Orquesta el turno delegando estado y servicios al ChatbotEngine."""

    def __init__(self, engine: ChatbotEngine) -> None:
        object.__setattr__(self, "_engine", engine)

    def __getattribute__(self, name: str) -> Any:
        # Respeta overrides a nivel de instancia del engine (campos del dataclass
        # y, sobre todo, los `patch.object(engine, "_metodo")` de los tests) antes
        # de resolver por el MRO de los mixins. Asi el patching sobre el engine
        # sigue afectando a la logica de turno aunque viva aqui.
        if not name.startswith("__"):
            engine = object.__getattribute__(self, "__dict__").get("_engine")
            if engine is not None:
                override = engine.__dict__.get(name)
                if override is not None:
                    return override
        return object.__getattribute__(self, name)

    def __getattr__(self, name: str) -> Any:
        # Solo se invoca cuando la busqueda normal falla: servicios y estado del
        # engine expuestos como property (no estan en engine.__dict__).
        return getattr(self.__dict__["_engine"], name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "_engine":
            object.__setattr__(self, name, value)
        else:
            setattr(self.__dict__["_engine"], name, value)
