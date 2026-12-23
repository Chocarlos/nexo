"""Hover LSP / AST / CodeGraph con degradacion honesta offline (I9.2)."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Protocol

from nexo.code_graph import CodeKnowledgeGraph
from nexo.code_graph_contracts import EdgeKind
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.execution_isolation import ExecutionIsolation, isolation_required, run_bounded_subprocess
from nexo.lsp.capabilities import LspCapabilityDetector, language_for_path
from nexo.lsp.models import LspQueryResult
from nexo.risk_policy import ProjectRiskPolicy

_TS_DECL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?P<kind>function|class|interface|type|const)\s+"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<sig>(?:\([^)]*\))?(?:\s*:\s*[^={]+)?)",
)
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class HoverProviderPort(Protocol):
    def get_hover(self, target: Path, rel: str, line: int, column: int) -> dict[str, object] | None: ...


def _safe_target(project_root: Path, rel_or_abs: str) -> tuple[Path, str] | None:
    root = project_root.resolve()
    raw = str(rel_or_abs or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    target = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    if is_link_or_reparse_point(target):
        return None
    try:
        rel = target.relative_to(root).as_posix()
    except ValueError:
        return None
    if not target.is_file():
        return None
    return target, rel


def _token_at(line_text: str, column: int) -> str:
    if not line_text:
        return ""
    col = max(0, min(len(line_text) - 1, max(0, column - 1)))
    for match in _IDENT_RE.finditer(line_text):
        if match.start() <= col <= match.end():
            return match.group(0)
    first = _IDENT_RE.search(line_text)
    return first.group(0) if first else ""


def _python_signature(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> tuple[str, str]:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(base) for base in node.bases)
        sig = f"class {node.name}({bases})" if bases else f"class {node.name}"
        return "class", sig
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    params = ast.unparse(node.args)
    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return "function", f"{prefix} {node.name}({params}){ret}"


def _python_hover(
    target: Path,
    rel: str,
    line: int,
    column: int,
    *,
    code_graph: CodeKnowledgeGraph | None,
) -> dict[str, object] | None:
    try:
        source_text = target.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source_text, filename=rel)
    except (OSError, SyntaxError):
        return None

    lines = source_text.splitlines()
    line_text = lines[line - 1] if 1 <= line <= len(lines) else ""
    token = _token_at(line_text, column)

    candidates: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = [
        node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    matched: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None = None
    for node in candidates:
        if node.lineno <= line <= (node.end_lineno or node.lineno):
            if matched is None or node.lineno >= matched.lineno:
                matched = node
    if (matched is None or (token and matched.name != token)) and token:
        for node in candidates:
            if node.name == token:
                matched = node
                break

    if matched is None:
        return None

    kind, signature = _python_signature(matched)
    doc = ast.get_docstring(matched) or ""
    source = "ast:python"
    graph_refs = 0
    if code_graph is not None and code_graph.is_ready():
        graph_nodes = code_graph.symbols_named(matched.name)
        if graph_nodes:
            source = "ast+code_graph:python"
            graph_refs = len(
                code_graph.edges_of(graph_nodes[0].id, direction="in", kinds=(EdgeKind.CALLS, EdgeKind.IMPORTS))
            )
    return {
        "symbol": matched.name,
        "kind": kind,
        "language": "python",
        "signature": signature,
        "documentation": doc,
        "source": source,
        "path": rel,
        "line": matched.lineno,
        "references_count": graph_refs,
    }


def _preceding_jsdoc(lines: list[str], decl_index: int) -> str:
    idx = decl_index - 1
    while idx >= 0 and not lines[idx].strip():
        idx -= 1
    if idx < 0 or not lines[idx].strip().endswith("*/"):
        return ""
    comment: list[str] = []
    while idx >= 0:
        raw = lines[idx].strip()
        comment.append(raw.lstrip("/*").rstrip("*/").strip())
        if raw.startswith("/*"):
            break
        idx -= 1
    return "\n".join(part for part in reversed(comment) if part).strip()


def _ts_hover(
    target: Path,
    rel: str,
    line: int,
    column: int,
    *,
    language: str,
    code_graph: CodeKnowledgeGraph | None,
) -> dict[str, object] | None:
    try:
        source_text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = source_text.splitlines()
    line_text = lines[line - 1] if 1 <= line <= len(lines) else ""
    token = _token_at(line_text, column)

    decls: list[tuple[int, str, str, str]] = []
    for idx, raw_line in enumerate(lines, start=1):
        match = _TS_DECL_RE.match(raw_line)
        if match:
            sig_tail = (match.group("sig") or "").strip()
            signature = f"{match.group('kind')} {match.group('name')}{sig_tail}".strip()
            decls.append((idx, match.group("kind"), match.group("name"), signature))

    picked: tuple[int, str, str, str] | None = None
    for entry in decls:
        if entry[0] == line:
            picked = entry
            break
    if picked is None and token:
        for entry in decls:
            if entry[2] == token:
                picked = entry
                break
    if picked is not None:
        doc = _preceding_jsdoc(lines, picked[0] - 1)
        source = f"ts-analyzer:{language}"
        if code_graph is not None and code_graph.is_ready() and code_graph.symbols_named(picked[2]):
            source = f"ts-analyzer+code_graph:{language}"
        return {
            "symbol": picked[2],
            "kind": picked[1],
            "language": language,
            "signature": picked[3],
            "documentation": doc,
            "source": source,
            "path": rel,
            "line": picked[0],
        }

    if code_graph is not None and code_graph.is_ready() and token:
        nodes = code_graph.symbols_named(token)
        if nodes:
            node = nodes[0]
            return {
                "symbol": node.name,
                "kind": str(node.kind),
                "language": language,
                "signature": f"{node.kind} {node.name}",
                "documentation": node.docstring_head or "",
                "source": f"code_graph:{language}",
                "path": node.path,
                "line": node.lineno or 1,
            }
    return None


def query_stdio_lsp_hover(
    server_cmd: tuple[str, ...],
    project_root: Path,
    target: Path,
    line: int,
    column: int,
    *,
    language: str,
) -> dict[str, object] | None:
    """Consulta opcional de LSP real por JSON-RPC stdio cuando esta disponible y aislado."""
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    root_uri = project_root.resolve().as_uri()
    file_uri = target.resolve().as_uri()

    def _frame(msg: dict[str, object]) -> bytes:
        body = json.dumps(msg).encode("utf-8")
        return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    messages = b"".join(
        [
            _frame(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"processId": None, "rootUri": root_uri, "capabilities": {}},
                }
            ),
            _frame({"jsonrpc": "2.0", "method": "initialized", "params": {}}),
            _frame(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {"textDocument": {"uri": file_uri, "languageId": language, "version": 1, "text": text}},
                }
            ),
            _frame(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "textDocument/hover",
                    "params": {
                        "textDocument": {"uri": file_uri},
                        "position": {"line": max(0, line - 1), "character": max(0, column - 1)},
                    },
                }
            ),
            _frame({"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": None}),
            _frame({"jsonrpc": "2.0", "method": "exit", "params": None}),
        ]
    )
    completed = run_bounded_subprocess(
        list(server_cmd),
        input_bytes=messages,
        timeout=3.0,
        cwd=project_root,
    )
    if completed is None:
        return None

    raw = completed.stdout.decode("utf-8", errors="replace")
    for part in raw.split("Content-Length:"):
        idx = part.find("{")
        if idx < 0:
            continue
        try:
            payload = json.loads(part[idx:].strip())
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("id") == 2 and isinstance(payload.get("result"), dict):
            contents = payload["result"].get("contents")
            doc = contents.get("value", "") if isinstance(contents, dict) else str(contents or "")
            if doc.strip():
                return {
                    "symbol": _token_at(
                        text.splitlines()[line - 1] if 1 <= line <= len(text.splitlines()) else "", column
                    ),
                    "kind": "lsp_hover",
                    "language": language,
                    "signature": doc.strip().splitlines()[0],
                    "documentation": doc.strip(),
                    "source": f"lsp:{Path(server_cmd[0]).name}",
                    "line": line,
                }
    return None


def resolve_hover(
    project_root: Path,
    path: str,
    line: int,
    column: int,
    *,
    detector: LspCapabilityDetector,
    code_graph: CodeKnowledgeGraph | None = None,
    hover_provider: HoverProviderPort | None = None,
    risk_policy: ProjectRiskPolicy | None = None,
    isolation: ExecutionIsolation | None = None,
) -> LspQueryResult:
    language = language_for_path(path)
    if language not in {"python", "typescript", "javascript"}:
        suffix = Path(str(path)).suffix or "(sin extension)"
        return LspQueryResult(
            available=False,
            kind="hover",
            payload=(),
            fallback_reason=f"tipo de archivo no soportado para hover: {suffix}",
        )

    safe = _safe_target(project_root, path)
    if safe is None:
        return LspQueryResult(
            available=False,
            kind="hover",
            payload=(),
            fallback_reason="archivo no encontrado o fuera del workspace",
        )
    target, rel = safe

    if hover_provider is not None:
        try:
            provided = hover_provider.get_hover(target, rel, line, column)
            if isinstance(provided, dict) and (provided.get("signature") or provided.get("documentation")):
                provided_payload = {**provided, "path": rel, "language": language}
                provided_payload.setdefault("source", f"lsp:{language}")
                return LspQueryResult(available=True, kind="hover", payload=(provided_payload,), fallback_reason="")
        except Exception:  # noqa: BLE001
            pass

    server_status = detector.server_for(language)
    risk_profile = str(getattr(risk_policy, "risk_profile", "") or "")
    host_isolated = isolation is not None and not getattr(isolation, "can_execute_untrusted", True)
    can_exec_host_lsp = not ((risk_policy is not None and isolation_required(risk_profile)) or host_isolated)
    if (
        server_status.available
        and server_status.server
        and can_exec_host_lsp
        and language in {"typescript", "javascript"}
    ):
        lsp_result = query_stdio_lsp_hover(
            (server_status.server, "--stdio"),
            project_root,
            target,
            line,
            column,
            language=language,
        )
        if lsp_result is not None:
            lsp_result["path"] = rel
            return LspQueryResult(available=True, kind="hover", payload=(lsp_result,), fallback_reason="")

    local_payload: dict[str, object] | None = None
    if language == "python":
        local_payload = _python_hover(target, rel, line, column, code_graph=code_graph)
    else:
        local_payload = _ts_hover(target, rel, line, column, language=language, code_graph=code_graph)

    if local_payload is not None:
        return LspQueryResult(available=True, kind="hover", payload=(local_payload,), fallback_reason="")

    reason = (
        server_status.reason
        if not server_status.available and server_status.reason
        else "sin informacion de simbolo o documentacion en esa posicion"
    )
    return LspQueryResult(available=False, kind="hover", payload=(), fallback_reason=reason)
