"""Tests de nexo.tool_schemas: hint-map -> JSON Schema y filtro de exposicion.

Ola C1 (T-INTEGRACION-ARNES). Cubre la traduccion conservadora de hint-maps,
la regla de exposicion al modelo (READ_ONLY o auto_allowed, mas mode), el
filtro http_only y el orden/tope deterministas de registry_tool_definitions.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.inventory import ProjectInventory
from nexo.llm_providers.base import ToolDefinition
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tool_schemas import (
    DEFAULT_TOOL_LIMIT,
    hint_schema_to_json_schema,
    registry_tool_definitions,
    tool_spec_to_definition,
)
from nexo.tools import AgentToolRegistry, ToolSpec


class HintSchemaTranslationTests(unittest.TestCase):
    def test_tipos_base_y_requeridos(self) -> None:
        schema = hint_schema_to_json_schema({"path": "string", "max_chars": "int", "workspace_only": "bool"})

        self.assertEqual(schema["type"], "object")
        self.assertEqual(
            schema["properties"],
            {"path": {"type": "string"}, "max_chars": {"type": "integer"}, "workspace_only": {"type": "boolean"}},
        )
        self.assertEqual(schema["required"], ["path", "max_chars", "workspace_only"])
        self.assertIs(schema["additionalProperties"], False)

    def test_opcional_por_sufijo_en_clave_o_en_valor(self) -> None:
        schema = hint_schema_to_json_schema(
            {"path": "string", "max_chars?": "int", "include_removable": "bool?", "flag?": "bool"}
        )

        self.assertEqual(sorted(schema["properties"]), ["flag", "include_removable", "max_chars", "path"])
        self.assertEqual(schema["required"], ["path"])
        self.assertEqual(schema["properties"]["max_chars"], {"type": "integer"})
        self.assertEqual(schema["properties"]["include_removable"], {"type": "boolean"})

    def test_desconocidos_y_no_string_cacen_a_string(self) -> None:
        schema = hint_schema_to_json_schema(
            {
                "paths": "list[string]",
                "command": "string|list[string]",
                "count": 3,
                "nothing": None,
                "payload": "object",
                "items": "array",
            }
        )

        self.assertEqual(
            schema["properties"],
            {
                "paths": {"type": "array", "items": {"type": "string"}},
                "command": {"type": "string"},
                "count": {"type": "string"},
                "nothing": {"type": "string"},
                "payload": {"type": "object"},
                "items": {"type": "array"},
            },
        )
        # Sin informacion de opcionalidad disponible, todo cae a requerido.
        self.assertEqual(schema["required"], ["paths", "command", "count", "nothing", "payload", "items"])

    def test_float_y_number_publican_number(self) -> None:
        schema = hint_schema_to_json_schema({"time_budget": "float?", "ratio": "number"})

        self.assertEqual(schema["properties"]["time_budget"], {"type": "number"})
        self.assertEqual(schema["properties"]["ratio"], {"type": "number"})
        self.assertEqual(schema["required"], ["ratio"])

    def test_listas_tipadas_con_items(self) -> None:
        schema = hint_schema_to_json_schema(
            {"paths": "list[string]", "counts": "list[int]", "weights?": "list[float]", "raw": "list[desconocido]"}
        )

        self.assertEqual(schema["properties"]["paths"], {"type": "array", "items": {"type": "string"}})
        self.assertEqual(schema["properties"]["counts"], {"type": "array", "items": {"type": "integer"}})
        self.assertEqual(schema["properties"]["weights"], {"type": "array", "items": {"type": "number"}})
        self.assertEqual(schema["properties"]["raw"], {"type": "array"})

    def test_union_de_literales_publica_enum(self) -> None:
        schema = hint_schema_to_json_schema({"mode": "auto|name_path|content|exhaustive?", "repeat": "a|a|b"})

        self.assertEqual(
            schema["properties"]["mode"],
            {"type": "string", "enum": ["auto", "name_path", "content", "exhaustive"]},
        )
        self.assertNotIn("mode", schema["required"])
        self.assertEqual(schema["properties"]["repeat"], {"type": "string", "enum": ["a", "b"]})

    def test_union_mezclada_de_tipos_sigue_conservadora(self) -> None:
        schema = hint_schema_to_json_schema(
            {"command": "string|list[string]", "rot": "auto||b", "tipo_mas_lista": "int|list[int]"}
        )

        self.assertEqual(schema["properties"]["command"], {"type": "string"})
        self.assertEqual(schema["properties"]["rot"], {"type": "string"})
        self.assertEqual(schema["properties"]["tipo_mas_lista"], {"type": "string"})

    def test_param_descriptions_se_adjuntan(self) -> None:
        schema = hint_schema_to_json_schema(
            {"path": "string", "max_chars?": "int", "sin_descripcion": "bool"},
            param_descriptions={"path": "Ruta del archivo.", "max_chars": "Presupuesto.", "ausente": "ignorada"},
        )

        self.assertEqual(schema["properties"]["path"], {"type": "string", "description": "Ruta del archivo."})
        self.assertEqual(schema["properties"]["max_chars"], {"type": "integer", "description": "Presupuesto."})
        self.assertEqual(schema["properties"]["sin_descripcion"], {"type": "boolean"})

    def test_paths_de_tests_es_lista_opcional(self) -> None:
        schema = hint_schema_to_json_schema({"paths": "list[string]?"})
        self.assertEqual(schema["properties"]["paths"], {"type": "array", "items": {"type": "string"}})
        self.assertEqual(schema["required"], [])

    def test_conserva_orden_de_insercion(self) -> None:
        schema = hint_schema_to_json_schema({"zeta": "string", "alpha": "int", "mid?": "bool"})

        self.assertEqual(list(schema["properties"]), ["zeta", "alpha", "mid"])
        self.assertEqual(schema["required"], ["zeta", "alpha"])

    def test_hint_vacio_produce_objeto_cerrado(self) -> None:
        self.assertEqual(
            hint_schema_to_json_schema({}),
            {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        )


class ToolSpecToDefinitionTests(unittest.TestCase):
    def test_read_only_se_traduce_completo(self) -> None:
        spec = ToolSpec(
            "read_file",
            "Lee un archivo local.",
            "READ_ONLY",
            input_schema={"path": "string", "max_chars?": "int"},
        )

        definition = tool_spec_to_definition(spec)

        self.assertIsInstance(definition, ToolDefinition)
        assert definition is not None
        self.assertEqual(definition.name, "read_file")
        self.assertEqual(definition.description, "Lee un archivo local.")
        self.assertEqual(definition.parameters["required"], ["path"])
        self.assertEqual(definition.parameters["properties"]["max_chars"], {"type": "integer"})
        self.assertIs(definition.parameters["additionalProperties"], False)

    def test_escritible_sin_auto_allowed_no_se_expone(self) -> None:
        spec = ToolSpec(
            "apply_patch",
            "Aplica patch.",
            "FILE_WRITE",
            requires_approval=True,
            auto_allowed=False,
        )

        self.assertIsNone(tool_spec_to_definition(spec))

    def test_escritible_con_auto_allowed_si_se_expone(self) -> None:
        spec = ToolSpec("write_file", "Escribe archivo.", "FILE_WRITE", requires_approval=True)

        self.assertIsNotNone(tool_spec_to_definition(spec))

    def test_mode_vacio_no_filtra_y_mode_incompatible_bloquea(self) -> None:
        spec = ToolSpec("run_tests", "Corre tests.", "SANDBOX", allowed_in_modes=("BUILD", "DEBUG"))

        self.assertIsNotNone(tool_spec_to_definition(spec, mode=""))
        self.assertIsNotNone(tool_spec_to_definition(spec, mode="build"))
        self.assertIsNone(tool_spec_to_definition(spec, mode="PLAN"))

    def test_http_exposed_false_no_bloquea_interna_pero_si_con_filtro_http(self) -> None:
        spec = ToolSpec("repair_patch", "Punto interno.", "FILE_WRITE", http_exposed=False)

        self.assertIsNotNone(tool_spec_to_definition(spec))
        self.assertIsNone(tool_spec_to_definition(spec, http_only_filter=True))
        http_spec = ToolSpec("read_file", "Lee archivo.", "READ_ONLY")
        self.assertIsNotNone(tool_spec_to_definition(http_spec, http_only_filter=True))

    def test_read_only_ignora_flags_de_aprobacion(self) -> None:
        # READ_ONLY se expone aunque requires_approval este marcado: la regla
        # de Ola C1 es risk_class READ_ONLY O auto_allowed.
        spec = ToolSpec("preview_patch", "Previsualiza patch.", "READ_ONLY", requires_approval=True, auto_allowed=False)

        self.assertIsNotNone(tool_spec_to_definition(spec))


class _StubRegistry:
    """Registry duck-typed minimo: solo la property specs que usa el modulo."""

    def __init__(self, specs: tuple[ToolSpec, ...]) -> None:
        self._specs = specs

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return self._specs


class _ListerRegistry:
    """Variante que solo expone list_tools(): documenta el fallback."""

    def __init__(self, specs: tuple[ToolSpec, ...]) -> None:
        self._specs = specs

    def list_tools(self) -> tuple[ToolSpec, ...]:
        return self._specs


def _stub_specs() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec("b_read", "Lectura.", "READ_ONLY", input_schema={"query": "string"}),
        ToolSpec("a_write", "Escritura bloqueada.", "FILE_WRITE", auto_allowed=False),
        ToolSpec("c_read_build", "Lectura restringida.", "READ_ONLY", allowed_in_modes=("BUILD",)),
        ToolSpec("d_write_auto", "Escritura auto.", "FILE_WRITE", input_schema={"path": "string", "approved?": "bool"}),
    )


class RegistryToolDefinitionsTests(unittest.TestCase):
    def test_registry_none_devuelve_tuple_vacia(self) -> None:
        self.assertEqual(registry_tool_definitions(None), ())

    def test_filtra_ordena_y_limite(self) -> None:
        registry = _StubRegistry(_stub_specs())

        definitions = registry_tool_definitions(registry)

        self.assertEqual([definition.name for definition in definitions], ["b_read", "c_read_build", "d_write_auto"])
        self.assertTrue(all(isinstance(definition, ToolDefinition) for definition in definitions))
        limited = registry_tool_definitions(registry, limit=2)
        self.assertEqual([definition.name for definition in limited], ["b_read", "c_read_build"])
        self.assertEqual(registry_tool_definitions(registry, limit=0), ())
        self.assertEqual(registry_tool_definitions(registry, limit=-3), ())

    def test_mode_filtra_por_allowed_in(self) -> None:
        registry = _StubRegistry(_stub_specs())

        # c_read_build solo vive en BUILD: en DEBUG queda fuera.
        names_debug = [definition.name for definition in registry_tool_definitions(registry, mode="DEBUG")]
        names_build = [definition.name for definition in registry_tool_definitions(registry, mode="BUILD")]

        self.assertEqual(names_debug, ["b_read", "d_write_auto"])
        self.assertEqual(names_build, ["b_read", "c_read_build", "d_write_auto"])

    def test_es_determinista_entre_llamadas(self) -> None:
        registry = _StubRegistry(_stub_specs())

        first = registry_tool_definitions(registry)
        second = registry_tool_definitions(registry)

        self.assertEqual(first, second)

    def test_fallback_list_tools_de_registries_duck_typed(self) -> None:
        definitions = registry_tool_definitions(_ListerRegistry(_stub_specs()))

        self.assertEqual([definition.name for definition in definitions], ["b_read", "c_read_build", "d_write_auto"])


class RealRegistryIntegrationTests(unittest.TestCase):
    def test_registry_real_expone_tools_de_lectura_de_forma_determinista(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "README.md").write_text("hello", encoding="utf-8")
            context = ProjectContextManager(root, ".chatbot_data")
            inventory = ProjectInventory(
                project_context=context, index_file=context.profile.index_file, max_file_chars=2000
            )
            inventory.refresh()
            registry = AgentToolRegistry(
                project_context=context,
                inventory=inventory,
                patcher=RepoPatcher(context),
                shell_runner=SafeShellRunner(project_root=context.profile.root_path, timeout_seconds=10),
            )

            definitions = registry_tool_definitions(registry)

            self.assertTrue(definitions)
            self.assertLessEqual(len(definitions), DEFAULT_TOOL_LIMIT)
            names = [definition.name for definition in definitions]
            self.assertEqual(names, sorted(names))
            self.assertIn("read_file", names)
            # auto_allowed=False y risk FILE_WRITE: nunca se anuncia al modelo.
            self.assertNotIn("apply_patch", names)
            self.assertEqual(definitions, registry_tool_definitions(registry))
            read_definition = next(definition for definition in definitions if definition.name == "read_file")
            self.assertIs(read_definition.parameters["additionalProperties"], False)
            # Paginacion: la ventana de lineas viaja en el schema con description.
            read_props = read_definition.parameters["properties"]
            self.assertIn("start_line", read_props)
            self.assertIn("end_line", read_props)
            self.assertEqual(read_props["start_line"]["type"], "integer")
            self.assertTrue(read_props["start_line"].get("description"))
            self.assertNotIn("start_line", read_definition.parameters["required"])
            # Las listas llegan tipadas al wire, no degradadas a string.
            many_definition = next(definition for definition in definitions if definition.name == "read_many_files")
            self.assertEqual(
                many_definition.parameters["properties"]["paths"],
                {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Lista de rutas dentro del proyecto (maximo 20).",
                },
            )

    def test_registry_real_con_mode_plan_excluye_tools_de_escritura(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            context = ProjectContextManager(root, ".chatbot_data")
            inventory = ProjectInventory(
                project_context=context, index_file=context.profile.index_file, max_file_chars=2000
            )
            inventory.refresh()
            registry = AgentToolRegistry(
                project_context=context,
                inventory=inventory,
                patcher=RepoPatcher(context),
                shell_runner=SafeShellRunner(project_root=context.profile.root_path, timeout_seconds=10),
            )

            names = [definition.name for definition in registry_tool_definitions(registry, mode="PLAN")]

            self.assertIn("read_file", names)
            self.assertNotIn("write_file", names)
            self.assertNotIn("apply_patch", names)


if __name__ == "__main__":
    unittest.main()
