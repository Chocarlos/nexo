"""Static file metrics for graph display; never execute repository code."""

from __future__ import annotations

import ast
from pathlib import PurePosixPath, PureWindowsPath

CEILING_FILE = "scripts/check_architecture.py"
CEILING_SOURCE = f"{CEILING_FILE}:LOC_CEILINGS"


def relative_graph_path(value: object) -> str | None:
    if not isinstance(value, str) or not value or PureWindowsPath(value).drive:
        return None
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or str(path) == ".":
        return None
    return str(path)


def integer_metadata(value: object, *, minimum: int = 0) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    return {
        path: number
        for raw, number in value.items()
        if (path := relative_graph_path(raw)) is not None and type(number) is int and minimum <= number <= 10_000_000
    }


def static_loc_ceilings(source: str) -> dict[str, int]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    found: dict[str, int] = {}
    declarations: set[ast.AST] = set()
    for statement in tree.body:
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
            if isinstance(statement, ast.AnnAssign)
            else []
        )
        if not any(isinstance(target, ast.Name) and target.id == "LOC_CEILINGS" for target in targets):
            continue
        declarations.update(targets)
        value = statement.value if isinstance(statement, (ast.Assign, ast.AnnAssign)) else None
        if not isinstance(value, ast.Dict):
            return {}
        try:
            found = integer_metadata(ast.literal_eval(value), minimum=1)
        except (ValueError, TypeError, SyntaxError, RecursionError):
            return {}
    # This is a declared static budget, not a Python evaluator. If code can
    # mutate the declaration, showing the original literal would be misleading.
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "LOC_CEILINGS":
            if isinstance(node.ctx, (ast.Store, ast.Del)) and node not in declarations:
                return {}
        if isinstance(node, (ast.Subscript, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if _references_ceilings(node.value):
                return {}
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if _references_ceilings(node.func.value) and node.func.attr not in {
                "get",
                "items",
                "keys",
                "values",
                "copy",
            }:
                return {}
        if isinstance(node, ast.Assign) and _references_ceilings(node.value):
            return {}  # aliases can mutate the same dictionary later
    return found


def _references_ceilings(node: ast.AST) -> bool:
    return any(isinstance(child, ast.Name) and child.id == "LOC_CEILINGS" for child in ast.walk(node))
