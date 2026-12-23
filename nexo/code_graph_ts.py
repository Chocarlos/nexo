"""Extractor TypeScript/JavaScript del grafo de codigo (Ola E).

Usa tree-sitter, que es una dependencia OPCIONAL (extra ``graph-ts``): si no esta instalada,
``tree_sitter_available()`` es False y el grafo indexa solo Python exactamente como antes. Nada aqui
importa tree-sitter al cargar el modulo; el runtime se resuelve de forma perezosa y cacheada.

El modulo es puro: recibe (ruta, texto) y devuelve hechos (simbolos, imports, llamadas, herencia,
menciones a rutas de otro lenguaje) o resuelve rutas contra un conjunto de rutas conocidas. La
construccion de nodos/aristas del grafo la hace ``CodeKnowledgeGraph`` con estos hechos; los ids de
nodo siguen las convenciones de Python (``ruta``, ``ruta::Nombre``, ``ruta::Clase.metodo``).
"""

from __future__ import annotations

import bisect
import importlib
import json
import posixpath
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from nexo.code_graph_contracts import EdgeKind, GraphEdge, GraphNode, NodeKind

TS_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
MAX_SOURCE_BYTES = 600_000
MAX_REFS_PER_FILE = 4000
MAX_MENTIONS_PER_FILE = 40
MAX_BARREL_DEPTH = 3
CALLS_CONFIDENCE = 0.7
MIRROR_CONFIDENCE = 0.6

# `./x.js` en un proyecto TS apunta, en disco, a `./x.ts`/`./x.tsx` (resolucion ESM de TypeScript).
_JS_TO_TS = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
_PROBE_ORDER = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_FUNCTION_VALUE_TYPES = frozenset({"arrow_function", "function_expression", "function", "generator_function"})
_WRAPPER_CALLS = frozenset({"memo", "forwardRef", "observer", "lazy", "styled", "withRouter", "connect"})
_PATH_MENTION_RE = re.compile(r"(?<![\w./@-])((?:[\w.-]+/)+[\w.-]+\.(?:py|tsx?|jsx?|mjs|cjs))\b")
_UPPER_START_RE = re.compile(r"^[A-Z]")
_LANGUAGE_BY_EXTENSION = {
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}


# ───────────────────────── disponibilidad ─────────────────────────


def is_ts_path(path: str) -> bool:
    return posixpath.splitext(path.replace("\\", "/"))[1].lower() in TS_EXTENSIONS


def language_family(path: str) -> str:
    """'py', 'ts' o '' segun la extension; la usa el grafo para no mezclar lenguajes en 'importadores'."""
    extension = posixpath.splitext(path.replace("\\", "/"))[1].lower()
    if extension in (".py", ".pyi"):
        return "py"
    if extension in TS_EXTENSIONS:
        return "ts"
    return ""


@dataclass(frozen=True)
class _Runtime:
    parser_cls: Any
    languages: Mapping[str, Any]


_RUNTIME_ERROR = ""


@lru_cache(maxsize=1)
def _runtime() -> _Runtime | None:
    global _RUNTIME_ERROR  # noqa: PLW0603 - razon cacheada junto al runtime
    try:
        tree_sitter = importlib.import_module("tree_sitter")
        typescript = importlib.import_module("tree_sitter_typescript")
        javascript = importlib.import_module("tree_sitter_javascript")
        language_cls = tree_sitter.Language
        languages = {
            "typescript": language_cls(typescript.language_typescript()),
            "tsx": language_cls(typescript.language_tsx()),
            "javascript": language_cls(javascript.language()),
        }
        runtime = _Runtime(parser_cls=tree_sitter.Parser, languages=languages)
        runtime.parser_cls(languages["typescript"])  # falla pronto si la ABI de la gramatica no coincide
    except Exception as exc:  # noqa: BLE001 - ImportError y desajustes de ABI degradan igual
        _RUNTIME_ERROR = f"{exc.__class__.__name__}: {exc}"[:160]
        return None
    return runtime


def tree_sitter_available() -> bool:
    return _runtime() is not None


def unavailable_reason() -> str:
    """Por que el soporte TS/JS esta apagado ('' si esta disponible)."""
    if _runtime() is not None:
        return ""
    return 'tree-sitter no disponible (instala el extra: pip install -e ".[graph-ts]")' + (
        f" [{_RUNTIME_ERROR}]" if _RUNTIME_ERROR else ""
    )


_local = threading.local()


def _parser_for(path: str) -> Any | None:
    runtime = _runtime()
    if runtime is None:
        return None
    language = _LANGUAGE_BY_EXTENSION.get(posixpath.splitext(path)[1].lower())
    if language is None:
        return None
    cache: dict[str, Any] = _local.__dict__.setdefault("parsers", {})
    parser = cache.get(language)
    if parser is None:
        parser = cache[language] = runtime.parser_cls(runtime.languages[language])
    return parser


def first_syntax_error(path: str, data: bytes) -> tuple[int, int] | None:
    """(linea, columna) 1-based del primer nodo ERROR/MISSING; None si el fuente
    parsea, la extension no es TS/JS o falta el extra ``graph-ts``.

    Lo usa el aviso de sintaxis tras escribir un archivo: nunca lanza.
    """
    try:
        parser = _parser_for(path)
        if parser is None:
            return None
        node = parser.parse(data).root_node
        if not node.has_error:
            return None
        while not (node.is_error or node.is_missing):
            child = next((item for item in node.children if item.has_error or item.is_missing), None)
            if child is None:
                break
            node = child
        row, column = node.start_point
        return int(row) + 1, int(column) + 1
    except Exception:  # noqa: BLE001 - diagnostico best-effort, sin extra o con ABI rota se omite
        return None


# ───────────────────────── hechos extraidos ─────────────────────────


@dataclass(frozen=True)
class TsSymbol:
    name: str  # "Foo" | "helper" | "Foo.bar"
    kind: NodeKind  # FUNCTION | CLASS | METHOD
    lineno: int
    doc: str | None
    start: int  # byte de inicio (atribucion de llamadas)
    end: int


@dataclass(frozen=True)
class TsImport:
    spec: str
    # (nombre_importado, nombre_local). Importado: "*" (namespace), "default" o el nombre exportado.
    bindings: tuple[tuple[str, str], ...]
    reexport: bool = False
    line: int = 0


@dataclass(frozen=True)
class TsRef:
    caller: str  # nombre del simbolo envolvente ("" = nivel modulo, se ignora)
    callee: str
    receiver: str  # objeto de una llamada miembro ("this", "ns", ...) o ""


@dataclass(frozen=True)
class TsFileFacts:
    symbols: tuple[TsSymbol, ...]
    imports: tuple[TsImport, ...]
    refs: tuple[TsRef, ...]
    inherits: tuple[tuple[str, str], ...]  # (clase hija, nombre base)
    mentions: tuple[str, ...]  # rutas de repo citadas en comentarios (espejos de contrato)
    default_name: str
    doc_head: str | None

    def lite(self) -> TsFileFacts:
        """Copia minima para resolver barriles (re-exports) sin retener llamadas ni simbolos."""
        return TsFileFacts(
            symbols=(),
            imports=tuple(item for item in self.imports if item.reexport),
            refs=(),
            inherits=(),
            mentions=(),
            default_name=self.default_name,
            doc_head=None,
        )


def _text(node: Any, data: bytes) -> str:
    return data[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _string_value(node: Any, data: bytes) -> str:
    if node is None:
        return ""
    raw = _text(node, data)
    return raw[1:-1] if len(raw) >= 2 and raw[0] in "\"'`" and raw[-1] == raw[0] else raw


def _doc_head(comment: Any, data: bytes) -> str | None:
    text = _text(comment, data).strip()
    for line in text.splitlines():
        cleaned = line.strip().lstrip("/*#! ").rstrip("*/ ").strip()
        if cleaned:
            return cleaned[:200]
    return None


def _leading_doc(node: Any, data: bytes) -> str | None:
    previous = node.prev_named_sibling
    if previous is not None and previous.type == "comment" and previous.end_point[0] + 1 >= node.start_point[0]:
        text = _text(previous, data)
        if text.startswith("/**"):
            return _doc_head(previous, data)
    return None


def extract_ts_facts(path: str, source: str) -> TsFileFacts | None:
    """Hechos de un archivo TS/JS, o None si tree-sitter no esta o el archivo no se puede analizar."""
    parser = _parser_for(path)
    if parser is None:
        return None
    data = source.encode("utf-8", errors="replace")
    if len(data) > MAX_SOURCE_BYTES:
        return None
    try:
        root = parser.parse(data).root_node
    except Exception:  # noqa: BLE001 - un archivo que rompe el parser degrada a nodo MODULE
        return None
    symbols: list[TsSymbol] = []
    inherits: list[tuple[str, str]] = []
    imports: list[TsImport] = []
    default_name = ""
    for statement in root.named_children:
        node = statement
        exported = statement.type == "export_statement"
        if exported:
            reexport = _reexport_from(statement, data)
            if reexport is not None:
                imports.append(reexport)
                continue
            declaration = statement.child_by_field_name("declaration")
            if declaration is None:
                value = statement.child_by_field_name("value")  # export default <expr>
                if value is not None and value.type == "identifier":
                    default_name = _text(value, data)
                continue
            node = declaration
            if any(child.type == "default" for child in statement.children):
                default_name = _declared_name(node, data) or default_name
        elif statement.type == "import_statement":
            parsed = _import_from(statement, data)
            if parsed is not None:
                imports.append(parsed)
            continue
        symbols.extend(_symbols_of(node, statement, data, inherits))
    refs_raw, dynamic_imports, mentions = _collect_references(root, data)
    imports.extend(dynamic_imports)
    ordered = sorted(symbols, key=lambda item: (item.start, -item.end))
    starts = [item.start for item in ordered]
    refs = tuple(
        TsRef(caller=_owner_of(ordered, starts, position), callee=callee, receiver=receiver)
        for position, callee, receiver in refs_raw
    )
    leading = root.named_children[0] if root.named_children else None
    doc_head = _doc_head(leading, data) if leading is not None and leading.type == "comment" else None
    return TsFileFacts(
        symbols=tuple(symbols),
        imports=tuple(imports),
        refs=refs,
        inherits=tuple(inherits),
        mentions=tuple(mentions),
        default_name=default_name,
        doc_head=doc_head,
    )


def _declared_name(node: Any, data: bytes) -> str:
    name = node.child_by_field_name("name")
    return _text(name, data) if name is not None else ""


def _import_from(node: Any, data: bytes) -> TsImport | None:
    source = node.child_by_field_name("source")
    spec = _string_value(source, data)
    if not spec:
        return None
    bindings: list[tuple[str, str]] = []
    for child in node.named_children:
        if child.type != "import_clause":
            continue
        for part in child.named_children:
            if part.type == "identifier":
                bindings.append(("default", _text(part, data)))
            elif part.type == "namespace_import":
                local = next((c for c in part.named_children if c.type == "identifier"), None)
                if local is not None:
                    bindings.append(("*", _text(local, data)))
            elif part.type == "named_imports":
                for specifier in part.named_children:
                    name = specifier.child_by_field_name("name")
                    alias = specifier.child_by_field_name("alias")
                    if name is not None:
                        original = _string_value(name, data) if name.type == "string" else _text(name, data)
                        bindings.append((original, _text(alias, data) if alias is not None else original))
    return TsImport(spec=spec, bindings=tuple(bindings), reexport=False, line=node.start_point[0] + 1)


def _reexport_from(node: Any, data: bytes) -> TsImport | None:
    """`export { a as b } from "./x"`, `export * from "./x"` o `export * as ns from "./x"`."""
    source = node.child_by_field_name("source")
    spec = _string_value(source, data)
    if not spec:
        return None
    bindings: list[tuple[str, str]] = []
    for child in node.named_children:
        if child.type == "export_clause":
            for specifier in child.named_children:
                name = specifier.child_by_field_name("name")
                alias = specifier.child_by_field_name("alias")
                if name is not None:
                    original = _text(name, data)
                    bindings.append((original, _text(alias, data) if alias is not None else original))
        elif child.type == "namespace_export":
            local = next((c for c in child.named_children if c.type == "identifier"), None)
            bindings.append(("*", _text(local, data) if local is not None else "*"))
    if not bindings:
        bindings.append(("*", "*"))  # `export * from`
    return TsImport(spec=spec, bindings=tuple(bindings), reexport=True, line=node.start_point[0] + 1)


def _symbols_of(node: Any, outer: Any, data: bytes, inherits: list[tuple[str, str]]) -> list[TsSymbol]:
    kind_type = node.type
    doc = _leading_doc(outer, data)
    line = node.start_point[0] + 1
    if kind_type in {"function_declaration", "generator_function_declaration"}:
        name = _declared_name(node, data)
        return [TsSymbol(name, NodeKind.FUNCTION, line, doc, node.start_byte, node.end_byte)] if name else []
    if kind_type in {"class_declaration", "abstract_class_declaration"}:
        return _class_symbols(node, doc, data, inherits)
    if kind_type in {"interface_declaration", "type_alias_declaration", "enum_declaration"}:
        name = _declared_name(node, data)
        if kind_type == "interface_declaration":
            for clause in node.named_children:
                if clause.type in {"extends_type_clause", "extends_clause"}:
                    for base in clause.named_children:
                        inherits.append((name, _base_name(base, data)))
        return [TsSymbol(name, NodeKind.CLASS, line, doc, node.start_byte, node.end_byte)] if name else []
    if kind_type in {"lexical_declaration", "variable_declaration"}:
        found: list[TsSymbol] = []
        for declarator in node.named_children:
            if declarator.type != "variable_declarator":
                continue
            name_node = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            if name_node is None or name_node.type != "identifier" or value is None:
                continue
            if _is_function_value(value, data):
                found.append(
                    TsSymbol(
                        _text(name_node, data),
                        NodeKind.FUNCTION,
                        declarator.start_point[0] + 1,
                        doc,
                        declarator.start_byte,
                        declarator.end_byte,
                    )
                )
        return found
    return []


def _is_function_value(value: Any, data: bytes) -> bool:
    if value.type in _FUNCTION_VALUE_TYPES:
        return True
    if value.type == "call_expression":
        callee = value.child_by_field_name("function")
        arguments = value.child_by_field_name("arguments")
        callee_name = _text(callee, data).rsplit(".", 1)[-1] if callee is not None else ""
        if callee_name in _WRAPPER_CALLS or (
            arguments is not None and any(arg.type in _FUNCTION_VALUE_TYPES for arg in arguments.named_children)
        ):
            return True
    if value.type in {"as_expression", "satisfies_expression", "parenthesized_expression"}:
        inner = value.named_children[0] if value.named_children else None
        return inner is not None and _is_function_value(inner, data)
    return False


def _base_name(node: Any, data: bytes) -> str:
    text = _text(node, data)
    return re.split(r"[<(\s]", text, maxsplit=1)[0].rsplit(".", 1)[-1]


def _class_symbols(node: Any, doc: str | None, data: bytes, inherits: list[tuple[str, str]]) -> list[TsSymbol]:
    name = _declared_name(node, data)
    if not name:
        return []
    symbols = [TsSymbol(name, NodeKind.CLASS, node.start_point[0] + 1, doc, node.start_byte, node.end_byte)]
    for child in node.named_children:
        if child.type != "class_heritage":
            continue
        for clause in child.named_children:
            # TS: extends_clause/implements_clause envuelven las bases; JS: la base es hija directa.
            bases = clause.named_children if clause.type in {"extends_clause", "implements_clause"} else [clause]
            for base in bases:
                if base.type in {"identifier", "type_identifier", "member_expression", "generic_type"}:
                    inherits.append((name, _base_name(base, data)))
    body = node.child_by_field_name("body")
    for member in body.named_children if body is not None else ():
        member_name_node = member.child_by_field_name("name") or member.child_by_field_name("property")
        if member_name_node is None or member_name_node.type not in {
            "property_identifier",
            "private_property_identifier",
        }:
            continue
        if member.type == "method_definition" or (
            member.type in {"public_field_definition", "field_definition"}
            and (value := member.child_by_field_name("value")) is not None
            and _is_function_value(value, data)
        ):
            member_name = _text(member_name_node, data)
            symbols.append(
                TsSymbol(
                    f"{name}.{member_name}",
                    NodeKind.METHOD,
                    member.start_point[0] + 1,
                    _leading_doc(member, data),
                    member.start_byte,
                    member.end_byte,
                )
            )
    return symbols


def _collect_references(root: Any, data: bytes) -> tuple[list[tuple[int, str, str]], list[TsImport], list[str]]:
    refs: list[tuple[int, str, str]] = []
    dynamic: list[TsImport] = []
    mentions: list[str] = []
    stack = [root]
    while stack:
        node = stack.pop()
        node_type = node.type
        if node_type == "call_expression":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            first = arguments.named_children[0] if arguments is not None and arguments.named_children else None
            if function is not None and function.type == "import" and first is not None and first.type == "string":
                dynamic.append(TsImport(_string_value(first, data), (), False, node.start_point[0] + 1))
            elif (
                function is not None
                and function.type == "identifier"
                and _text(function, data) == "require"
                and first is not None
                and first.type == "string"
            ):
                dynamic.append(TsImport(_string_value(first, data), (), False, node.start_point[0] + 1))
            elif function is not None and len(refs) < MAX_REFS_PER_FILE:
                callee, receiver = _callee_of(function, data)
                if callee:
                    refs.append((node.start_byte, callee, receiver))
        elif node_type == "new_expression":
            constructor = node.child_by_field_name("constructor")
            if constructor is not None and len(refs) < MAX_REFS_PER_FILE:
                callee, receiver = _callee_of(constructor, data)
                if callee:
                    refs.append((node.start_byte, callee, receiver))
        elif node_type in {"jsx_self_closing_element", "jsx_opening_element"}:
            name = node.child_by_field_name("name")
            if name is not None and len(refs) < MAX_REFS_PER_FILE:
                parts = _text(name, data).split(".")
                if _UPPER_START_RE.match(parts[-1]):  # <Foo/> es un componente; <div/> no
                    refs.append((node.start_byte, parts[-1], parts[0] if len(parts) > 1 else ""))
        elif node_type == "comment" and len(mentions) < MAX_MENTIONS_PER_FILE:
            for match in _PATH_MENTION_RE.finditer(_text(node, data)):
                mentions.append(match.group(1).removeprefix("./"))
        stack.extend(reversed(node.named_children))
    return refs, dynamic, mentions


def _callee_of(function: Any, data: bytes) -> tuple[str, str]:
    if function.type == "identifier":
        return _text(function, data), ""
    if function.type == "member_expression":
        prop = function.child_by_field_name("property")
        obj = function.child_by_field_name("object")
        if prop is None:
            return "", ""
        receiver = _text(obj, data) if obj is not None and obj.type in {"identifier", "this"} else ""
        return _text(prop, data), receiver
    return "", ""


def _owner_of(ordered: list[TsSymbol], starts: list[int], position: int) -> str:
    index = bisect.bisect_right(starts, position) - 1
    steps = 0
    while index >= 0 and steps < 64:
        candidate = ordered[index]
        if candidate.start <= position < candidate.end:
            return candidate.name
        index -= 1
        steps += 1
    return ""


# ───────────────────────── nodos ─────────────────────────


def ts_symbol_id(path: str, name: str) -> str:
    return f"{path}::{name}"


def build_ts_nodes(
    path: str, facts: TsFileFacts | None, *, risk_score: float, is_test: bool, module_id: str
) -> list[GraphNode]:
    """Nodos MODULE/TEST + FUNCTION/CLASS/METHOD con los mismos ids y nombres que el extractor Python."""
    nodes = [
        GraphNode(
            id=module_id,
            kind=NodeKind.TEST if is_test else NodeKind.MODULE,
            path=path,
            name=path.rsplit("/", 1)[-1],
            lineno=1,
            risk_score=risk_score,
            docstring_head=facts.doc_head if facts is not None else None,
        )
    ]
    for symbol in facts.symbols if facts is not None else ():
        nodes.append(
            GraphNode(
                id=ts_symbol_id(path, symbol.name),
                kind=symbol.kind,
                path=path,
                name=symbol.name,
                lineno=symbol.lineno,
                risk_score=risk_score,
                docstring_head=symbol.doc,
            )
        )
    return nodes


# ───────────────────────── resolucion de imports ─────────────────────────


@dataclass(frozen=True)
class TsAliases:
    """`compilerOptions.paths` / `baseUrl` de tsconfig/jsconfig, ya traducidos a rutas del repo."""

    # (prefijo, sufijo, con_comodin, plantillas de ruta con "*")
    patterns: tuple[tuple[str, str, bool, tuple[str, ...]], ...] = ()
    base_urls: tuple[str, ...] = ()


def parse_tsconfig_aliases(configs: Mapping[str, str]) -> TsAliases:
    """Lee tsconfig/jsconfig {ruta_en_repo: texto} y devuelve los alias. Tolera comentarios y comas finales."""
    patterns: list[tuple[str, str, bool, tuple[str, ...]]] = []
    base_urls: list[str] = []
    for config_path, text in sorted(configs.items()):
        try:
            payload = json.loads(re.sub(r",(\s*[}\]])", r"\1", _strip_json_comments(text)))
        except ValueError:
            continue
        options = payload.get("compilerOptions") if isinstance(payload, dict) else None
        if not isinstance(options, dict):
            continue
        directory = posixpath.dirname(config_path)
        base = options.get("baseUrl")
        base_dir = posixpath.normpath(posixpath.join(directory, base)) if isinstance(base, str) else directory
        if isinstance(base, str):
            base_urls.append(base_dir)
        paths = options.get("paths")
        if not isinstance(paths, dict):
            continue
        for pattern, targets in paths.items():
            if not isinstance(pattern, str) or not isinstance(targets, list):
                continue
            prefix, star, suffix = pattern.partition("*")
            templates = tuple(
                posixpath.normpath(posixpath.join(base_dir, target)) for target in targets if isinstance(target, str)
            )
            if templates:
                patterns.append((prefix, suffix, bool(star), templates))
    return TsAliases(patterns=tuple(patterns), base_urls=tuple(base_urls))


def _strip_json_comments(text: str) -> str:
    out: list[str] = []
    in_string = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < len(text):
                out.append(text[index + 1])
                index += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            out.append(char)
        elif text.startswith("//", index):
            newline = text.find("\n", index)
            index = len(text) if newline < 0 else newline - 1
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 1
        else:
            out.append(char)
        index += 1
    return "".join(out)


def _probe(base: str, known: set[str]) -> str | None:
    base = posixpath.normpath(base)
    if base.startswith("../") or base == "..":
        return None
    stem, extension = posixpath.splitext(base)
    candidates: list[str] = []
    if extension in TS_EXTENSIONS:
        candidates.append(base)
        candidates.extend(stem + replacement for replacement in _JS_TO_TS.get(extension, ()))
    if extension not in TS_EXTENSIONS or extension in _JS_TO_TS:
        candidates.extend(base + suffix for suffix in _PROBE_ORDER)
        candidates.extend(f"{base}/index{suffix}" for suffix in _PROBE_ORDER)
    for candidate in candidates:
        if candidate in known:
            return candidate
    return None


def resolve_ts_import(src_path: str, spec: str, known: set[str], aliases: TsAliases | None = None) -> str | None:
    """Ruta (del repo) a la que apunta ``spec`` desde ``src_path``, o None si es externa/no resoluble."""
    if not spec or spec.startswith(("http:", "https:", "data:", "node:")):
        return None
    if spec.startswith("."):
        return _probe(posixpath.join(posixpath.dirname(src_path), spec), known)
    if aliases is not None:
        for prefix, suffix, wildcard, templates in aliases.patterns:
            if wildcard:
                if not (spec.startswith(prefix) and spec.endswith(suffix) and len(spec) >= len(prefix) + len(suffix)):
                    continue
                captured = spec[len(prefix) : len(spec) - len(suffix)]
            elif spec == prefix:
                captured = ""
            else:
                continue
            for template in templates:
                found = _probe(template.replace("*", captured), known)
                if found:
                    return found
        for base in aliases.base_urls:
            found = _probe(posixpath.join(base, spec), known)
            if found:
                return found
    return None


# ───────────────────────── aristas ─────────────────────────


class TsEdgeBuilder:
    """Aristas IMPORTS/INHERITS/CALLS de archivos TS/JS contra los simbolos ya presentes en el grafo.

    ``known_paths`` son los modulos TS/JS del grafo; ``funcs``/``classes`` mapean ruta -> {nombre: id}
    (mismos indices que usa el extractor Python); ``lite`` guarda los re-exports de archivos sin cambios
    para seguir barriles (`index.ts`) hasta ``MAX_BARREL_DEPTH`` saltos.
    """

    def __init__(
        self,
        *,
        known_paths: set[str],
        funcs: Mapping[str, Mapping[str, str]],
        classes: Mapping[str, Mapping[str, str]],
        lite: Mapping[str, TsFileFacts],
        has_node: Callable[[str], bool],
        aliases: TsAliases | None = None,
    ) -> None:
        self._known = known_paths
        self._funcs = funcs
        self._classes = classes
        self._lite = lite
        self._has_node = has_node
        self._aliases = aliases

    def edges_for(self, path: str, facts: TsFileFacts) -> tuple[list[GraphEdge], set[str]]:
        """(aristas, rutas internas importadas). Lo segundo alimenta TESTED_BY."""
        edges: list[GraphEdge] = []
        imported: set[str] = set()
        alias_to_symbol: dict[str, str] = {}
        namespace_to_path: dict[str, str] = {}
        for item in facts.imports:
            target = resolve_ts_import(path, item.spec, self._known, self._aliases)
            if target is None or target == path:
                continue
            edges.append(GraphEdge(src=path, dst=target, kind=EdgeKind.IMPORTS))
            imported.add(target)
            if item.reexport:
                continue
            for original, local in item.bindings:
                if original == "*":
                    namespace_to_path[local] = target
                    continue
                symbol = self._lookup(target, self._default_of(target) if original == "default" else original, 0)
                if symbol:
                    alias_to_symbol[local] = symbol
        edges.extend(self._inherits(path, facts, alias_to_symbol))
        edges.extend(self._calls(path, facts, alias_to_symbol, namespace_to_path))
        return edges, imported

    def _default_of(self, path: str) -> str:
        entry = self._lite.get(path)
        return entry.default_name if entry is not None and entry.default_name else "default"

    def _lookup(self, path: str, name: str, depth: int) -> str:
        symbol = self._funcs.get(path, {}).get(name) or self._classes.get(path, {}).get(name)
        if symbol or depth >= MAX_BARREL_DEPTH:
            return symbol or ""
        barrel = self._lite.get(path)
        if barrel is None:
            return ""
        for reexport in barrel.imports:
            target = resolve_ts_import(path, reexport.spec, self._known, self._aliases)
            if target is None:
                continue
            for original, local in reexport.bindings:
                if original == "*" and local == "*":
                    found = self._lookup(target, name, depth + 1)
                elif local == name:
                    found = self._lookup(target, original, depth + 1)
                else:
                    continue
                if found:
                    return found
        return ""

    def _inherits(self, path: str, facts: TsFileFacts, alias_to_symbol: Mapping[str, str]) -> list[GraphEdge]:
        same = self._classes.get(path, {})
        edges: list[GraphEdge] = []
        for child, base in facts.inherits:
            child_id = same.get(child)
            target = same.get(base) or alias_to_symbol.get(base)
            if child_id and target and target != child_id:
                edges.append(GraphEdge(src=child_id, dst=target, kind=EdgeKind.INHERITS))
        return edges

    def _calls(
        self,
        path: str,
        facts: TsFileFacts,
        alias_to_symbol: Mapping[str, str],
        namespace_to_path: Mapping[str, str],
    ) -> list[GraphEdge]:
        same_funcs = self._funcs.get(path, {})
        same_classes = self._classes.get(path, {})
        edges: list[GraphEdge] = []
        seen: set[tuple[str, str]] = set()
        for ref in facts.refs:
            if not ref.caller:
                continue  # llamadas a nivel modulo (describe(...), registros): sin simbolo origen
            caller_id = ts_symbol_id(path, ref.caller)
            target = ""
            if ref.receiver == "this" and "." in ref.caller:
                own_id = ts_symbol_id(path, f"{ref.caller.split('.', 1)[0]}.{ref.callee}")
                target = own_id if self._has_node(own_id) else ""
            elif ref.receiver in namespace_to_path:
                target = self._lookup(namespace_to_path[ref.receiver], ref.callee, 0)
            if not target:
                target = (
                    same_funcs.get(ref.callee) or same_classes.get(ref.callee) or alias_to_symbol.get(ref.callee, "")
                )
            if target and target != caller_id and (caller_id, target) not in seen:
                seen.add((caller_id, target))
                edges.append(GraphEdge(src=caller_id, dst=target, kind=EdgeKind.CALLS, confidence=CALLS_CONFIDENCE))
        return edges


def mirror_edges(path: str, facts: TsFileFacts, python_modules: set[str]) -> list[GraphEdge]:
    """IMPORTS de confianza baja desde un archivo TS/JS hacia el modulo Python que cita como fuente.

    Es la unica forma de que `impact_surface` de un `.py` alcance a sus espejos TypeScript (p.ej.
    `desktop/src/shared/protocol.ts` -> `nexo/bridge/protocol.py`): el contrato se cita en un comentario,
    no se importa. Solo comentarios (no cadenas) y solo si la ruta existe como modulo Python del grafo.
    """
    edges: list[GraphEdge] = []
    for mention in dict.fromkeys(facts.mentions):
        if mention in python_modules and mention != path:
            edges.append(GraphEdge(src=path, dst=mention, kind=EdgeKind.IMPORTS, confidence=MIRROR_CONFIDENCE))
    return edges
