from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ChunkSpec:
    kind: str
    label: str
    start_line: int
    end_line: int
    content: str
    summary: str
    dependencies: tuple[str, ...]
    keywords: tuple[str, ...]
    # Metadata estructural (campos nuevos con default -> compatibles con
    # consumidores existentes del RAG/grafo). Para Python:
    #   qualified_name: nombre cualificado estable (p.ej. "Clase.metodo").
    #   signature: firma (incluye decoradores y cabecera def/class).
    #   docstring: docstring si existe.
    #   parent: contenedor cualificado ("" si es top-level).
    qualified_name: str = ""
    signature: str = ""
    docstring: str = ""
    parent: str = ""


def parse_python_source(content: str) -> ast.Module | None:
    """Parser AST compartido para estructura Python; None si el codigo no parsea."""
    try:
        return ast.parse(content)
    except SyntaxError:
        return None


def _py_signature(node: ast.AST, lines: list[str]) -> str:
    """Firma de una def/class: decoradores + cabecera hasta el inicio del cuerpo.

    Incluye decoradores (p.ej. @staticmethod/@classmethod) y soporta firmas
    multilinea. Para one-liners cae a la propia linea de definicion.
    """
    deco = list(getattr(node, "decorator_list", []) or [])
    def_line = getattr(node, "lineno", 1)
    start = min([def_line, *[getattr(d, "lineno", def_line) for d in deco]]) if deco else def_line
    body = list(getattr(node, "body", []) or [])
    end = (getattr(body[0], "lineno", def_line) - 1) if body else def_line
    if end < start:
        end = def_line
    signature = "\n".join(lines[start - 1 : end]).strip()
    if signature:
        return signature
    return lines[def_line - 1].strip() if 0 <= def_line - 1 < len(lines) else ""


class ProjectChunker:
    def chunk(
        self,
        *,
        path: Path,
        content: str,
        dependencies: list[str] | tuple[str, ...],
    ) -> list[ChunkSpec]:
        suffix = path.suffix.lower()
        if suffix == ".py":
            specs = self._python_chunk_specs(content, dependencies)
            if specs:
                return specs
        if suffix in {".js", ".jsx", ".ts", ".tsx"}:
            specs = self._js_chunk_specs(content, dependencies)
            if specs:
                return specs
        if suffix in {".env", ".toml", ".json", ".yaml", ".yml", ".md"} or path.name.startswith(".env"):
            specs = self._config_chunk_specs(content, dependencies)
            if specs:
                return specs
        return [self._file_chunk_spec(content, dependencies)]

    def _python_chunk_specs(self, content: str, dependencies: list[str] | tuple[str, ...]) -> list[ChunkSpec]:
        # Chunking estructural por AST. Top-level: funciones y clases. Dentro de
        # cada clase se emite ADEMAS un chunk por metodo (incluye async, static y
        # classmethod), con qualified_name estable y relacion clase->metodo, para
        # que clases grandes no produzcan un unico chunk gigante (y no se pierdan
        # metodos por recorte). Las clases anidadas se recorren recursivamente
        # (qualified_name con puntos). Las funciones anidadas dentro de funciones
        # quedan dentro del chunk de su funcion contenedora (limitacion explicita).
        lines = content.splitlines()
        specs: list[ChunkSpec] = []
        tree = parse_python_source(content)
        if tree is None:
            return specs
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                specs.append(self._py_callable_spec(node, parent_qualified="", lines=lines, dependencies=dependencies))
            elif isinstance(node, ast.ClassDef):
                self._emit_py_class(node, parent_qualified="", lines=lines, dependencies=dependencies, specs=specs)
        return specs

    def _emit_py_class(
        self,
        node: ast.ClassDef,
        *,
        parent_qualified: str,
        lines: list[str],
        dependencies: list[str] | tuple[str, ...],
        specs: list[ChunkSpec],
    ) -> None:
        qualified = f"{parent_qualified}.{node.name}" if parent_qualified else node.name
        start = node.lineno
        end = getattr(node, "end_lineno", node.lineno)
        chunk_content = "\n".join(lines[start - 1 : end])
        specs.append(
            self._spec(
                "class",
                f"class {qualified}",
                start,
                end,
                chunk_content,
                dependencies,
                qualified_name=qualified,
                signature=_py_signature(node, lines),
                docstring=ast.get_docstring(node) or "",
                parent=parent_qualified,
            )
        )
        for child in node.body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                specs.append(
                    self._py_callable_spec(
                        child, parent_qualified=qualified, lines=lines, dependencies=dependencies, kind="method"
                    )
                )
            elif isinstance(child, ast.ClassDef):
                self._emit_py_class(
                    child, parent_qualified=qualified, lines=lines, dependencies=dependencies, specs=specs
                )

    def _py_callable_spec(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        parent_qualified: str,
        lines: list[str],
        dependencies: list[str] | tuple[str, ...],
        kind: str = "function",
    ) -> ChunkSpec:
        qualified = f"{parent_qualified}.{node.name}" if parent_qualified else node.name
        start = node.lineno
        end = getattr(node, "end_lineno", node.lineno)
        chunk_content = "\n".join(lines[start - 1 : end])
        return self._spec(
            kind,
            f"{kind} {qualified}",
            start,
            end,
            chunk_content,
            dependencies,
            qualified_name=qualified,
            signature=_py_signature(node, lines),
            docstring=ast.get_docstring(node) or "",
            parent=parent_qualified,
        )

    def _js_chunk_specs(self, content: str, dependencies: list[str] | tuple[str, ...]) -> list[ChunkSpec]:
        lines = content.splitlines()
        patterns = [
            (r"^\s*export\s+class\s+([A-Za-z0-9_]+)", "class"),
            (r"^\s*class\s+([A-Za-z0-9_]+)", "class"),
            (r"^\s*export\s+(?:async\s+)?function\s+([A-Za-z0-9_]+)", "function"),
            (r"^\s*(?:async\s+)?function\s+([A-Za-z0-9_]+)", "function"),
            (r"^\s*export\s+const\s+([A-Za-z0-9_]+)\s*=", "symbol"),
            (r"^\s*const\s+([A-Za-z0-9_]+)\s*=", "symbol"),
        ]
        specs: list[ChunkSpec] = []
        for index, line in enumerate(lines, start=1):
            for pattern, kind in patterns:
                match = re.search(pattern, line)
                if not match:
                    continue
                end = self._find_js_end(content, index)
                chunk_content = "\n".join(lines[index - 1 : end])
                specs.append(self._spec(kind, f"{kind} {match.group(1)}", index, end, chunk_content, dependencies))
                break
        return specs

    def _config_chunk_specs(self, content: str, dependencies: list[str] | tuple[str, ...]) -> list[ChunkSpec]:
        lines = content.splitlines()
        if not lines:
            return []
        specs: list[ChunkSpec] = []
        boundaries = [1]
        boundaries.extend(
            index for index, line in enumerate(lines, start=1) if index > 1 and line.strip().startswith(("#", "[", "{"))
        )
        boundaries.append(len(lines) + 1)
        for start, end_marker in zip(boundaries, boundaries[1:]):
            block = "\n".join(lines[start - 1 : end_marker - 1]).strip()
            if not block:
                continue
            label = lines[start - 1].strip()[:80] or f"bloque {start}"
            specs.append(self._spec("section", label, start, max(start, end_marker - 1), block, dependencies))
        return specs

    def _file_chunk_spec(self, content: str, dependencies: list[str] | tuple[str, ...]) -> ChunkSpec:
        line_count = max(1, len(content.splitlines()))
        return self._spec("file", "archivo completo", 1, line_count, content, dependencies)

    def _spec(
        self,
        kind: str,
        label: str,
        start_line: int,
        end_line: int,
        content: str,
        dependencies: list[str] | tuple[str, ...],
        *,
        qualified_name: str = "",
        signature: str = "",
        docstring: str = "",
        parent: str = "",
    ) -> ChunkSpec:
        deps = tuple(sorted({str(item) for item in dependencies}))
        summary = self._one_line_summary(label, content)
        keywords = self._keywords_from(label, summary, deps)
        return ChunkSpec(
            kind=kind,
            label=label,
            start_line=start_line,
            end_line=end_line,
            content=content,
            summary=summary,
            dependencies=deps,
            keywords=keywords,
            qualified_name=qualified_name,
            signature=signature,
            docstring=docstring,
            parent=parent,
        )

    @staticmethod
    def _one_line_summary(label: str, content: str) -> str:
        line_count = max(1, len(content.splitlines()))
        return f"{label}: bloque semantico de {line_count} lineas"

    @staticmethod
    def _keywords_from(primary_text: str, secondary_text: str, dependencies: tuple[str, ...]) -> tuple[str, ...]:
        joined = "\n".join([primary_text, secondary_text, " ".join(dependencies)])
        tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_./-]{1,40}", joined.lower())
        filtered: dict[str, int] = {}
        for token in tokens:
            token = token.strip("./-")
            if len(token) <= 2:
                continue
            filtered[token] = filtered.get(token, 0) + 1
        return tuple(token for token, _ in sorted(filtered.items(), key=lambda item: item[1], reverse=True)[:30])

    @classmethod
    def _find_js_end(cls, source: str, start_line: int) -> int:
        line_offsets = cls._line_offsets(source)
        if not line_offsets:
            return 1
        start_index = line_offsets[min(max(start_line - 1, 0), len(line_offsets) - 1)]
        depth = 0
        saw_brace = False
        in_string: str | None = None
        in_line_comment = False
        in_block_comment = False
        in_regex = False
        template_depth = 0
        last_significant = ""
        i = start_index
        while i < len(source):
            ch = source[i]
            nxt = source[i + 1] if i + 1 < len(source) else ""
            if in_line_comment:
                if ch == "\n":
                    in_line_comment = False
                i += 1
                continue
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if in_regex:
                if ch == "\\" and nxt:
                    i += 2
                    continue
                if ch == "[":
                    i = cls._skip_js_regex_character_class(source, i + 1)
                    continue
                if ch == "/":
                    in_regex = False
                    last_significant = "/"
                i += 1
                continue
            if in_string:
                if ch == "\\" and nxt:
                    i += 2
                    continue
                if in_string == "`" and ch == "$" and nxt == "{":
                    template_depth += 1
                    depth += 1
                    saw_brace = True
                    i += 2
                    continue
                if ch == in_string:
                    if in_string != "`" or template_depth == 0:
                        in_string = None
                i += 1
                continue
            if ch in ("'", '"', "`"):
                in_string = ch
                i += 1
                continue
            if ch == "/" and nxt == "/":
                in_line_comment = True
                i += 2
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            if ch == "/" and cls._is_js_regex_start(source, i, last_significant):
                in_regex = True
                i += 1
                continue
            if ch == "{":
                depth += 1
                saw_brace = True
                last_significant = "{"
            elif ch == "}":
                depth -= 1
                if template_depth > 0:
                    template_depth -= 1
                    in_string = "`"
                elif saw_brace and depth <= 0:
                    return source.count("\n", 0, i) + 1
                last_significant = "}"
            elif not ch.isspace():
                last_significant = ch
            i += 1
        return len(source.splitlines()) or 1

    @staticmethod
    def _line_offsets(source: str) -> list[int]:
        offsets = [0]
        for index, char in enumerate(source):
            if char == "\n" and index + 1 < len(source):
                offsets.append(index + 1)
        return offsets

    @staticmethod
    def _skip_js_regex_character_class(source: str, start: int) -> int:
        i = start
        while i < len(source):
            ch = source[i]
            nxt = source[i + 1] if i + 1 < len(source) else ""
            if ch == "\\" and nxt:
                i += 2
                continue
            if ch == "]":
                return i + 1
            i += 1
        return len(source)

    @staticmethod
    def _is_js_regex_start(source: str, index: int, last_significant: str) -> bool:
        if last_significant in {
            "",
            "(",
            "[",
            "{",
            "=",
            ":",
            ",",
            "!",
            "?",
            ";",
            "+",
            "-",
            "*",
            "%",
            "^",
            "&",
            "|",
            "<",
            ">",
        }:
            return True
        prefix = source[:index].rstrip()
        for keyword in ("return", "case", "throw", "typeof", "instanceof", "delete", "void", "new"):
            if prefix.endswith(keyword):
                return True
        return False
