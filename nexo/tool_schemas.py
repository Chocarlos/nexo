"""Publicacion de JSON Schema de ToolSpec para tools nativas.

Ola C1 del programa T-INTEGRACION-ARNES. Las tools internas viven como
``ToolSpec`` en ``nexo/tools.py`` con ``input_schema`` tipo hint-map
(``{param: "string"|"int"|"bool"}``, sufijo ``?`` = opcional), mientras que el
contrato de providers habla JSON Schema via ``ToolDefinition``
(``nexo/llm_providers/base.py``). Este modulo es la frontera unica entre ambos
formatos y tambien conserva los esquemas completos registrados por una tool.
Es puro (sin IO) y no importa nada de ``model_caller``. Los
argumentos que el modelo devuelva siguen siendo input NO confiable: la
validacion real vive en las fences de ejecucion (Ola C2), no en el schema.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import TYPE_CHECKING, Any

from nexo.llm_providers.base import ToolDefinition
from nexo.multi_edit import EDIT_LIST_SCHEMA

if TYPE_CHECKING:
    # Solo para anotaciones: nexo.tools no importa llm_providers, pero evitar
    # el import en runtime mantiene este modulo ligero y libre de ciclos.
    from nexo.tools import AgentToolRegistry, ToolSpec

# Tope defensivo por defecto de definiciones anunciadas por registry.
DEFAULT_TOOL_LIMIT = 64

# Hint reconocido -> tipo JSON Schema. Cualquier otro valor cae a "string".
_HINT_TYPE_MAP: dict[str, str] = {
    "string": "string",
    "int": "integer",
    "bool": "boolean",
    "float": "number",
    "number": "number",
    "object": "object",
    "array": "array",
}

# Formas "list[T]": items tipados para los arrays que los handlers esperan.
_LIST_HINT_RE = re.compile(r"^list\[([^\[\]]+)\]$")


def _is_type_hint(value: str) -> bool:
    """True si el segmento es un tipo (base o list[...]) y no un literal."""
    return value in _HINT_TYPE_MAP or _LIST_HINT_RE.match(value) is not None


def _hint_property(value_hint: str) -> dict[str, object]:
    """Traduce un hint de valor (ya sin sufijo ``?``) a una propiedad JSON Schema.

    - Tipo base del mapa -> ``{"type": ...}``.
    - ``list[T]`` con T conocido -> array con ``items`` tipado; T desconocido
      -> array sin ``items`` (sigue siendo mas honesto que "string").
    - Union de literales (``auto|name_path|content``) -> ``enum`` de strings.
    - Union que mezcla tipos (``string|list[string]``) -> "string": anyOf se
      digiere mal en decodificacion restringida (Ollama/vLLM structured).
    """
    if value_hint == "list[file_edit]":
        return deepcopy(EDIT_LIST_SCHEMA)
    if value_hint == "sha256":
        return {"type": "string", "pattern": "^[0-9a-fA-F]{64}$"}
    if value_hint in _HINT_TYPE_MAP:
        return {"type": _HINT_TYPE_MAP[value_hint]}
    list_match = _LIST_HINT_RE.match(value_hint)
    if list_match:
        item_hint = list_match.group(1).strip()
        if item_hint in _HINT_TYPE_MAP:
            return {"type": "array", "items": {"type": _HINT_TYPE_MAP[item_hint]}}
        return {"type": "array"}
    if "|" in value_hint:
        segments = [segment.strip() for segment in value_hint.split("|")]
        if segments and all(segment and not _is_type_hint(segment) for segment in segments):
            unique: list[str] = []
            for segment in segments:
                if segment not in unique:
                    unique.append(segment)
            return {"type": "string", "enum": unique}
    return {"type": "string"}


_RISK_READ_ONLY = "READ_ONLY"


def hint_schema_to_json_schema(
    hint: dict[str, object],
    *,
    param_descriptions: dict[str, str] | None = None,
) -> dict[str, object]:
    """Traduce un hint-map de ``ToolSpec.input_schema`` a JSON Schema de objeto.

    Reglas del contrato de hint-maps (ver los specs reales en ``nexo/tools.py``):

    - Clave con sufijo ``?`` (``"max_chars?"``) o valor con sufijo ``?``
      (``"int?"``) declara el parametro opcional: entra a ``properties`` y NO a
      ``required``. Sin ningun sufijo, el parametro es requerido.
    - Tipos reconocidos: ``string``/``int``/``bool``/``float``/``object``/
      ``array`` (``int`` se publica como ``"integer"`` y ``float``/``number``
      como ``"number"``).
    - ``list[T]`` con T conocido publica ``{"type": "array", "items": ...}``;
      los handlers que esperan listas dejan de recibir schemas degradados.
    - Union de literales (``auto|name_path``) publica ``enum`` de strings.
    - Decision conservadora documentada: valores no-string (``3``, ``None``,
      dicts), unions que mezclan tipos (``string|list[string]``) y tipos
      desconocidos se tratan como ``"string"``. Es el tipo mas permisivo de
      validar en el wire: evita que el schema rechaze por tipo un parametro que
      el handler real si acepta, dejando la validacion estricta a las fences.
    - ``param_descriptions`` agrega la ``description`` de cada parametro que
      declare el spec (clave por nombre, sin sufijo ``?``).
    - Se preserva el orden de insercion del hint-map tanto en ``properties``
      como en ``required`` (dicts y listas ordenados).

    Un hint vacio produce el schema objeto cerrado sin propiedades (todas las
    tools READ_ONLY sin parametros usan esa forma). Un hint que no sea dict se
    trata como vacio por la misma razon conservadora.
    """
    properties: dict[str, object] = {}
    required: list[str] = []
    descriptions = param_descriptions or {}
    for raw_name, raw_value in hint.items() if isinstance(hint, dict) else {}:
        name = str(raw_name)
        optional = name.endswith("?")
        if optional:
            name = name[:-1]
        value_hint = str(raw_value).strip() if isinstance(raw_value, str) else ""
        if value_hint.endswith("?"):
            optional = True
            value_hint = value_hint[:-1].strip()
        prop = _hint_property(value_hint)
        description = descriptions.get(name)
        if description:
            prop["description"] = str(description)
        properties[name] = prop
        if not optional:
            required.append(name)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def tool_spec_to_definition(spec: ToolSpec, *, mode: str = "", http_only_filter: bool = False) -> ToolDefinition | None:
    """Convierte un ``ToolSpec`` en ``ToolDefinition``, o None si no se expone.

    Regla de exposicion al modelo (Ola C1): solo se anuncian las tools
    read-only (``risk_class == "READ_ONLY"``) o con ``auto_allowed=True``; el
    resto (p. ej. ``apply_patch`` con ``auto_allowed=False``) pertenece al
    protocolo de aprobacion. Las tools MCP externas gobernadas tambien se
    anuncian: su invocacion solo crea una solicitud al host, nunca ejecuta el
    efecto ni se autoaprueba. Si ``mode`` no esta
    vacio, se exige ademas ``spec.allowed_in(mode)``.

    ``http_exposed=False`` NO bloquea la exposicion interna al modelo: ese
    flag gobierna las superficies externas (HTTP/MCP). Quien arma el discovery
    externo pasa ``http_only_filter=True`` para exigir tambien
    ``spec.http_exposed``.
    """
    if spec is None:  # tolerancia frente a registries parcialmente construidos
        return None
    mode_name = str(mode or "").strip()
    if mode_name and not spec.allowed_in(mode_name):
        return None
    external_mcp = (
        getattr(spec, "audit_label", "").startswith("mcp_external:")
        and spec.risk_class == "SHELL_UNSAFE"
        and spec.requires_approval
        and not spec.auto_allowed
        and spec.side_effects
    )
    if spec.risk_class != _RISK_READ_ONLY and not spec.auto_allowed and not external_mcp:
        return None
    if http_only_filter and not spec.http_exposed:
        return None
    schema = spec.input_schema
    # WIRING:P4: delegate_subagents declara su esquema completo en el registro.
    # WIRING:P8: las herramientas thread_* tambien declaran sus esquemas completos.
    object_schema = schema.get("type") == "object" and isinstance(schema.get("properties"), dict)
    if external_mcp and not object_schema:
        return None
    return ToolDefinition(
        name=spec.name,
        description=spec.description,
        parameters=deepcopy(schema)
        if object_schema
        else hint_schema_to_json_schema(schema, param_descriptions=spec.param_descriptions),
    )


def registry_tool_definitions(
    registry: AgentToolRegistry | None,
    *,
    mode: str = "",
    limit: int = DEFAULT_TOOL_LIMIT,
) -> tuple[ToolDefinition, ...]:
    """Aplica ``tool_spec_to_definition`` a todo el registry con orden y tope estables.

    Itera la superficie real de ``AgentToolRegistry`` (la property ``specs``;
    el registry no define ``list_tools``; se acepta como fuente alternativa un
    metodo ``list_tools()`` para registries duck-typed), traduce cada spec con
    ``tool_spec_to_definition`` (mismo ``mode``), ordena por nombre para que el
    resultado sea determinista entre procesos y recorta a ``limit``
    definiciones como tope defensivo del prompt (``limit <= 0`` devuelve
    vacio). Un registry ``None`` devuelve la tuple vacia.
    """
    if registry is None:
        return ()
    # Superficie duck-typed: la property specs del registry real o el metodo
    # list_tools() de registries alternativos.
    raw_specs: Any = getattr(registry, "specs", None)
    if raw_specs is None:
        fallback_lister = getattr(registry, "list_tools", None)
        raw_specs = fallback_lister() if callable(fallback_lister) else ()
    if callable(raw_specs):  # tolera method/property aun no evaluada
        raw_specs = raw_specs()
    # Visibilidad dinamica por registry (p.ej. las web tools solo existen para el modelo si el permiso
    # de red de la conversacion las cubre). Un registry duck-typed sin el predicado muestra todo.
    visible = getattr(registry, "tool_visible", None)
    definitions = [
        definition
        for spec in tuple(raw_specs)
        if (not callable(visible) or visible(getattr(spec, "name", "")))
        and (definition := tool_spec_to_definition(spec, mode=mode)) is not None
    ]
    definitions.sort(key=lambda definition: definition.name)
    return tuple(definitions[: max(0, int(limit))])
