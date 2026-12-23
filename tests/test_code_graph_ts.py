"""Ola E: grafo TypeScript/JavaScript (tree-sitter opcional) y aristas entre lenguajes."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from graph_project_helpers import TempProjectCase, build_graph, edge_triples, write_project

from nexo.code_graph import _is_test_path
from nexo.code_graph_contracts import EdgeKind, NodeKind
from nexo.code_graph_ts import (
    TsAliases,
    TsEdgeBuilder,
    TsFileFacts,
    TsImport,
    TsRef,
    TsSymbol,
    extract_ts_facts,
    is_ts_path,
    language_family,
    mirror_edges,
    parse_tsconfig_aliases,
    resolve_ts_import,
    tree_sitter_available,
    unavailable_reason,
)

requires_tree_sitter = unittest.skipUnless(tree_sitter_available(), "tree-sitter no instalado (extra graph-ts)")

KNOWN = {
    "src/a.ts",
    "src/b.tsx",
    "src/lib/index.ts",
    "src/lib/util.ts",
    "src/legacy.js",
    "src/types.d.ts",
    "pkg/mod.mjs",
}


class ResolveImportTests(unittest.TestCase):
    def test_relative_specs_probe_extensions_and_index(self) -> None:
        cases = {
            ("src/a.ts", "./b"): "src/b.tsx",
            ("src/a.ts", "./lib"): "src/lib/index.ts",
            ("src/a.ts", "./lib/util"): "src/lib/util.ts",
            ("src/lib/util.ts", "../a"): "src/a.ts",
            ("src/a.ts", "./legacy"): "src/legacy.js",
            ("src/a.ts", "./b.tsx"): "src/b.tsx",
        }
        for (src, spec), expected in cases.items():
            with self.subTest(src=src, spec=spec):
                self.assertEqual(resolve_ts_import(src, spec, KNOWN), expected)

    def test_esm_js_suffix_points_to_the_ts_source(self) -> None:
        self.assertEqual(resolve_ts_import("src/a.ts", "./lib/util.js", KNOWN), "src/lib/util.ts")

    def test_external_and_escaping_specs_are_not_resolved(self) -> None:
        for spec in ("react", "@scope/pkg", "node:fs", "../../outside", "https://x/y.js", ""):
            with self.subTest(spec=spec):
                self.assertIsNone(resolve_ts_import("src/a.ts", spec, KNOWN))

    def test_tsconfig_paths_and_base_url(self) -> None:
        aliases = parse_tsconfig_aliases(
            {
                "tsconfig.json": """{
                  // comentario de linea
                  "compilerOptions": {
                    /* bloque */ "baseUrl": ".",
                    "paths": { "@/*": ["src/*"], "lib": ["src/lib/index.ts"], },
                  }
                }"""
            }
        )

        self.assertEqual(resolve_ts_import("pkg/x.ts", "@/a", KNOWN, aliases), "src/a.ts")
        self.assertEqual(resolve_ts_import("pkg/x.ts", "lib", KNOWN, aliases), "src/lib/index.ts")
        self.assertEqual(resolve_ts_import("pkg/x.ts", "src/b", KNOWN, aliases), "src/b.tsx")  # baseUrl
        self.assertIsNone(resolve_ts_import("pkg/x.ts", "react", KNOWN, aliases))

    def test_broken_tsconfig_is_ignored(self) -> None:
        self.assertEqual(parse_tsconfig_aliases({"tsconfig.json": "{no es json"}), TsAliases())

    def test_helpers(self) -> None:
        self.assertTrue(is_ts_path("a/b.tsx"))
        self.assertFalse(is_ts_path("a/b.py"))
        self.assertEqual([language_family(p) for p in ("a.py", "a.ts", "a.md")], ["py", "ts", ""])

    def test_ts_test_path_conventions(self) -> None:
        for path in ("src/Composer.test.tsx", "e2e/flow.spec.ts", "src/__tests__/x.ts", "tests/test_a.py"):
            with self.subTest(path=path):
                self.assertTrue(_is_test_path(path))
        for path in ("src/Composer.tsx", "src/latest.ts", "nexo/contest.py"):
            with self.subTest(path=path):
                self.assertFalse(_is_test_path(path))


def _facts(**overrides: object) -> TsFileFacts:
    base: dict[str, object] = {
        "symbols": (),
        "imports": (),
        "refs": (),
        "inherits": (),
        "mentions": (),
        "default_name": "",
        "doc_head": None,
    }
    base.update(overrides)
    return TsFileFacts(**base)  # type: ignore[arg-type]


class EdgeBuilderTests(unittest.TestCase):
    """La logica de aristas no necesita tree-sitter: se alimenta con hechos construidos a mano."""

    def _builder(self, lite: dict[str, TsFileFacts] | None = None) -> TsEdgeBuilder:
        funcs = {
            "src/b.ts": {"helper": "src/b.ts::helper"},
            "src/a.ts": {"main": "src/a.ts::main", "K.m": "src/a.ts::K.m", "m": "src/a.ts::K.m", "n": "src/a.ts::K.n"},
            "src/c.ts": {"Def": "src/c.ts::Def", "util": "src/c.ts::util"},
        }
        classes = {"src/a.ts": {"K": "src/a.ts::K", "Base": "src/a.ts::Base"}}
        nodes = {
            "src/a.ts::main",
            "src/a.ts::K.m",
            "src/a.ts::K.n",
            "src/a.ts::K",
            "src/a.ts::Base",
            "src/b.ts::helper",
            "src/c.ts::Def",
            "src/c.ts::util",
        }
        return TsEdgeBuilder(
            known_paths={"src/a.ts", "src/b.ts", "src/c.ts", "src/index.ts"},
            funcs=funcs,
            classes=classes,
            lite=lite or {},
            has_node=lambda node_id: node_id in nodes,
        )

    def test_named_default_and_namespace_imports_resolve_to_symbols(self) -> None:
        facts = _facts(
            imports=(
                TsImport("./b", (("helper", "h"),)),
                TsImport("./c", (("default", "D"), ("*", "ns"))),
            ),
            refs=(
                TsRef("main", "h", ""),
                TsRef("main", "D", ""),
                TsRef("main", "util", "ns"),
                TsRef("", "ignorado", ""),
            ),
        )
        lite = {"src/c.ts": _facts(default_name="Def")}

        edges, imported = self._builder(lite).edges_for("src/a.ts", facts)

        calls = {(e.src, e.dst) for e in edges if e.kind is EdgeKind.CALLS}
        self.assertEqual(
            calls,
            {
                ("src/a.ts::main", "src/b.ts::helper"),
                ("src/a.ts::main", "src/c.ts::Def"),
                ("src/a.ts::main", "src/c.ts::util"),
            },
        )
        self.assertEqual(imported, {"src/b.ts", "src/c.ts"})
        self.assertTrue(all(e.confidence < 1.0 for e in edges if e.kind is EdgeKind.CALLS))

    def test_this_calls_and_inheritance_stay_inside_the_class(self) -> None:
        facts = _facts(refs=(TsRef("K.m", "n", "this"),), inherits=(("K", "Base"), ("K", "Fuera")))

        edges, _ = self._builder().edges_for("src/a.ts", facts)

        self.assertIn(("src/a.ts::K.m", "src/a.ts::K.n"), {(e.src, e.dst) for e in edges if e.kind is EdgeKind.CALLS})
        self.assertEqual(
            {(e.src, e.dst) for e in edges if e.kind is EdgeKind.INHERITS},
            {("src/a.ts::K", "src/a.ts::Base")},
        )

    def test_barrel_reexports_are_followed(self) -> None:
        barrel = _facts(imports=(TsImport("./b", (("*", "*"),), reexport=True),))
        facts = _facts(imports=(TsImport("./index", (("helper", "helper"),)),), refs=(TsRef("main", "helper", ""),))

        edges, _ = self._builder({"src/index.ts": barrel}).edges_for("src/a.ts", facts)

        self.assertIn(
            ("src/a.ts::main", "src/b.ts::helper"),
            {(e.src, e.dst) for e in edges if e.kind is EdgeKind.CALLS},
        )

    def test_reexport_cycles_terminate(self) -> None:
        a = _facts(imports=(TsImport("./b", (("*", "*"),), reexport=True),))
        b = _facts(imports=(TsImport("./a", (("*", "*"),), reexport=True),))
        builder = TsEdgeBuilder(
            known_paths={"src/a.ts", "src/b.ts", "src/x.ts"},
            funcs={},
            classes={},
            lite={"src/a.ts": a, "src/b.ts": b},
            has_node=lambda _id: False,
        )
        facts = _facts(imports=(TsImport("./a", (("nada", "nada"),)),), refs=(TsRef("f", "nada", ""),))

        edges, _ = builder.edges_for("src/x.ts", facts)

        self.assertEqual([e.kind for e in edges], [EdgeKind.IMPORTS])

    def test_mirror_edges_only_target_known_python_modules(self) -> None:
        facts = _facts(mentions=("nexo/bridge/protocol.py", "otro/no_existe.py", "src/a.ts", "nexo/bridge/protocol.py"))

        edges = mirror_edges("src/a.ts", facts, {"nexo/bridge/protocol.py", "src/a.ts"})

        self.assertEqual([(e.src, e.dst, e.confidence) for e in edges], [("src/a.ts", "nexo/bridge/protocol.py", 0.6)])
        self.assertTrue(all(e.kind is EdgeKind.IMPORTS for e in edges))

    def test_symbol_dataclass_is_hashable_and_frozen(self) -> None:
        symbol = TsSymbol("f", NodeKind.FUNCTION, 1, None, 0, 10)
        self.assertEqual({symbol}, {symbol})


@requires_tree_sitter
class ExtractorTests(unittest.TestCase):
    SOURCE = """// Espejo de contrato: nexo/bridge/protocol.py (fuente de verdad)
import type { A } from "./a";
import B, { c as d } from "../b.js";
import * as ns from "./ns";
import "./side";
export { e } from "./e";
export * from "./star";
export * as nss from "./nss";
/** Doc de F */
export const F = (x: number) => { d(x); ns.go(); return <Comp a={1}/>; };
export default function G() { return F(1); }
export class K extends Base implements Iface {
  private m(a: string): void { this.n(); helper(); }
  async n() {}
  arrow = () => { new Other(); };
}
interface Iface extends Parent { x: number }
type T = { a: string };
enum E { A, B }
const lazy = () => import("./lazy");
const r = require("./cjs");
const Memo = React.memo(() => <div/>);
"""

    def setUp(self) -> None:
        facts = extract_ts_facts("src/x.tsx", self.SOURCE)
        assert facts is not None
        self.facts = facts

    def test_symbols_kinds_and_docs(self) -> None:
        by_name = {s.name: s for s in self.facts.symbols}

        self.assertEqual(by_name["F"].kind, NodeKind.FUNCTION)
        self.assertEqual(by_name["F"].doc, "Doc de F")
        self.assertEqual(by_name["K"].kind, NodeKind.CLASS)
        for method in ("K.m", "K.n", "K.arrow"):
            self.assertEqual(by_name[method].kind, NodeKind.METHOD)
        for type_like in ("Iface", "T", "E"):
            self.assertEqual(by_name[type_like].kind, NodeKind.CLASS)
        self.assertEqual(by_name["Memo"].kind, NodeKind.FUNCTION)  # React.memo(() => ...)
        self.assertEqual(self.facts.default_name, "G")
        self.assertIn("Espejo de contrato", self.facts.doc_head or "")

    def test_imports_reexports_and_dynamic_loads(self) -> None:
        specs = {(i.spec, i.reexport): i.bindings for i in self.facts.imports}

        self.assertEqual(specs[("../b.js", False)], (("default", "B"), ("c", "d")))
        self.assertEqual(specs[("./ns", False)], (("*", "ns"),))
        self.assertEqual(specs[("./e", True)], (("e", "e"),))
        self.assertEqual(specs[("./star", True)], (("*", "*"),))
        self.assertEqual(specs[("./nss", True)], (("*", "nss"),))
        for dynamic in ("./lazy", "./cjs", "./side"):
            self.assertIn((dynamic, False), specs)

    def test_references_are_attributed_to_the_enclosing_symbol(self) -> None:
        refs = {(r.caller, r.callee, r.receiver) for r in self.facts.refs}

        self.assertIn(("F", "d", ""), refs)
        self.assertIn(("F", "go", "ns"), refs)
        self.assertIn(("F", "Comp", ""), refs)  # JSX <Comp/>
        self.assertNotIn(("F", "div", ""), refs)  # etiquetas HTML en minuscula no son componentes
        self.assertIn(("K.m", "n", "this"), refs)
        self.assertIn(("K.arrow", "Other", ""), refs)  # new Other()
        self.assertIn(("G", "F", ""), refs)

    def test_inheritance_and_mentions(self) -> None:
        self.assertEqual(set(self.facts.inherits), {("K", "Base"), ("K", "Iface"), ("Iface", "Parent")})
        self.assertEqual(self.facts.mentions, ("nexo/bridge/protocol.py",))

    def test_javascript_and_broken_sources_do_not_crash(self) -> None:
        js = extract_ts_facts("lib/a.js", "class A extends B { go() { run(); } }\nmodule.exports = A;\n")
        broken = extract_ts_facts("lib/b.ts", "export function ( {{{ nope")

        assert js is not None
        self.assertEqual({s.name for s in js.symbols}, {"A", "A.go"})
        self.assertIn(("A", "B"), js.inherits)
        self.assertIsNotNone(broken)  # tree-sitter es tolerante a errores: extrae lo que puede

    def test_oversized_source_is_skipped(self) -> None:
        self.assertIsNone(extract_ts_facts("big.ts", "x" * 700_000))


GRAPH_FILES = {
    "pkg/__init__.py": "",
    "pkg/base.py": "def base_fn():\n    return 1\n",
    "src/a.ts": (
        "// Espejo de pkg/base.py (fuente de verdad)\n"
        'import { helperTs } from "./b";\n'
        'import Default, * as ns from "./c";\n'
        "export function main() { helperTs(); ns.util(); return Default(); }\n"
    ),
    "src/b.ts": "export function helperTs() { return 1; }\n",
    "src/c.ts": "export default function Def() { return 2; }\nexport function util() { return 3; }\n",
    "src/index.ts": 'export * from "./b";\nexport { main } from "./a";\n',
    "src/View.tsx": (
        'import { helperTs } from "./index";\nimport { Panel } from "./Panel";\n'
        "export const View = () => { helperTs(); return <Panel/>; };\n"
    ),
    "src/Panel.tsx": "export function Panel() { return null; }\n",
    "src/b.test.ts": 'import { helperTs } from "./b";\ntest("b", () => { helperTs(); });\n',
    "src/Klass.ts": "export class Base0 {}\nexport class Sub extends Base0 { m() { this.n(); } n() {} }\n",
    "tsconfig.json": '{ // alias\n "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"] } } }\n',
    "src/viaalias.ts": 'import { helperTs } from "@/b";\nexport function viaAlias() { helperTs(); }\n',
}


@requires_tree_sitter
class TsGraphIntegrationTests(TempProjectCase):
    def setUp(self) -> None:
        self.root = self.make_root()
        write_project(self.root, GRAPH_FILES)
        self.graph, self.inventory = build_graph(self.root)

    def test_nodes_and_language_stats(self) -> None:
        ids = set(self.graph._nodes)

        for expected in (
            "src/a.ts",
            "src/a.ts::main",
            "src/View.tsx::View",
            "src/Klass.ts::Sub",
            "src/Klass.ts::Sub.m",
        ):
            self.assertIn(expected, ids)
        self.assertEqual(self.graph._nodes["src/b.test.ts"].kind, NodeKind.TEST)
        stats = self.graph.stats()
        self.assertEqual(stats["ts_support"], "activo")
        self.assertEqual(stats["files_by_language"]["ts"], 9)

    def test_imports_calls_inherits_and_tested_by(self) -> None:
        imports = edge_triples(self.graph, "imports")
        calls = edge_triples(self.graph, "calls")

        self.assertIn(("src/a.ts", "src/b.ts"), imports)
        self.assertIn(("src/View.tsx", "src/index.ts"), imports)
        self.assertIn(("src/index.ts", "src/b.ts"), imports)  # barril -> modulo real
        self.assertIn(("src/viaalias.ts", "src/b.ts"), imports)  # alias de tsconfig
        self.assertIn(("src/a.ts::main", "src/b.ts::helperTs"), calls)
        self.assertIn(("src/a.ts::main", "src/c.ts::util"), calls)  # ns.util()
        self.assertIn(("src/a.ts::main", "src/c.ts::Def"), calls)  # import default
        self.assertIn(("src/View.tsx::View", "src/b.ts::helperTs"), calls)  # a traves del barril
        self.assertIn(("src/View.tsx::View", "src/Panel.tsx::Panel"), calls)  # JSX
        self.assertIn(("src/Klass.ts::Sub.m", "src/Klass.ts::Sub.n"), calls)  # this.n()
        self.assertIn(("src/Klass.ts::Sub", "src/Klass.ts::Base0"), edge_triples(self.graph, "inherits"))
        self.assertIn(("src/b.ts", "src/b.test.ts"), edge_triples(self.graph, "tested_by"))

    def test_python_change_reaches_typescript_mirrors_but_not_import_metrics(self) -> None:
        self.assertIn(("src/a.ts", "pkg/base.py"), edge_triples(self.graph, "imports"))

        impact = self.graph.impact_surface(["pkg/base.py"])

        self.assertIn("src/a.ts", impact.direct_dependents)
        self.assertIn("src/index.ts", self.graph.get_dependents(["pkg/base.py"], depth=2))
        self.assertEqual(self.graph.get_import_dependents(["pkg/base.py"], depth=2), [])  # solo Python importa Python

    def test_incremental_update_add_change_and_delete(self) -> None:
        (self.root / "src" / "d.ts").write_text(
            'import { helperTs } from "./b";\nexport function d() { helperTs(); }\n'
        )
        (self.root / "src" / "b.ts").write_text(
            "export function helperTs() { return 1; }\nexport function extra() {}\n"
        )
        (self.root / "src" / "Panel.tsx").unlink()

        self.graph.update_files(["src/d.ts", "src/b.ts", "src/Panel.tsx"])

        calls = edge_triples(self.graph, "calls")
        self.assertIn(("src/d.ts::d", "src/b.ts::helperTs"), calls)
        self.assertIn("src/b.ts::extra", self.graph._nodes)
        self.assertNotIn("src/Panel.tsx::Panel", self.graph._nodes)
        # Lo que dependia de b.ts (fuera del lote) conserva sus aristas.
        self.assertIn(("src/a.ts::main", "src/b.ts::helperTs"), calls)
        # Barril: View sigue resolviendo helperTs a traves de index.ts tras el update.
        self.assertIn(("src/View.tsx::View", "src/b.ts::helperTs"), calls)

    def test_operator_switch_turns_typescript_off(self) -> None:
        with patch.dict(os.environ, {"NEXO_GRAPH_TS_ENABLED": "0"}):
            self.graph.build_from_inventory()
            label = self.graph.stats()["ts_support"]

        self.assertFalse(any(path.endswith(".ts") for path in {n.path for n in self.graph._nodes.values()}))
        self.assertIn("desactivado", label)
        self.assertIn("pkg/base.py", self.graph._nodes)


class DegradationTests(TempProjectCase):
    """Sin tree-sitter el grafo indexa solo Python, como antes de la Ola E (se ejercita siempre)."""

    def test_graph_without_tree_sitter_is_python_only(self) -> None:
        root = self.make_root()
        write_project(root, GRAPH_FILES)

        with (
            patch("nexo.code_graph.tree_sitter_available", return_value=False),
            patch(
                "nexo.code_graph.unavailable_reason",
                return_value='tree-sitter no disponible (instala el extra: pip install -e ".[graph-ts]")',
            ),
        ):
            graph, _ = build_graph(root)
            stats = graph.stats()

        self.assertTrue(graph.is_ready())
        self.assertEqual(set(stats["files_by_language"]), {"py"})
        self.assertIn("graph-ts", str(stats["ts_support"]))
        self.assertIn("pkg/base.py", graph._nodes)
        self.assertNotIn("src/a.ts", graph._nodes)

    def test_unavailable_reason_names_the_extra(self) -> None:
        if tree_sitter_available():
            self.assertEqual(unavailable_reason(), "")
        else:
            self.assertIn("graph-ts", unavailable_reason())


if __name__ == "__main__":
    unittest.main()
