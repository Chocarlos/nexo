"""Gate mecanico de arquitectura (T7): ciclos de import y ratchet de LOC.

Ratchet, no aspiracion: congela las componentes ciclicas y los tamanos de los
hotspots conocidos HOY y falla solo ante regresiones nuevas (ciclo nuevo, ciclo
que crece, hotspot que supera su techo o modulo que supera el techo generico de
LOC). Reducir la baseline es bienvenido y se reporta como mejora disponible.

Uso:
    python scripts/check_architecture.py            # gate (exit 0/1)
    python scripts/check_architecture.py --list     # inventario actual
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "nexo"

# Baseline de ciclos module-level permitidos (componentes fuertemente conexas).
# El gate falla si aparece una SCC que no este aqui (nueva o crecida).
ALLOWED_CYCLES: tuple[frozenset[str], ...] = ()


# Techos de lineas fisicas para hotspots historicos (valor actual + margen ~5%).
# Crecer un hotspot por encima del techo exige decision consciente, no drift.
LOC_CEILINGS: dict[str, int] = {
    # Techo = LOC actual al introducir el gate + margen ~5%.
    # 2026-10-25 (Ola F, T-INTEGRACION-ARNES): +5 lineas de pegamento para el
    # dispatch de /skill (handler en commands/skill_commands.py, modulo nuevo).
    # Decision consciente del integrador: extraer el dispatcher completo de
    # builtin.py es un refactor fuera del alcance del cierre del programa.
    "nexo/commands/builtin.py": 960,
    "nexo/core.py": 509,
    "nexo/http_handlers/payloads.py": 369,
    # 2026-10-29 (#0223): +11 por telemetria del loop de tools (callbacks al
    # seam) y lean prepass (gate + threading del flag). La logica nueva vive en
    # turn_context_flow (assemble_lean_context/_assemble_context_base) y en
    # turn_tools_seam (lean_prepass_enabled/turn_tool_loop_available); lo que
    # queda aqui es pegamento del ciclo.
    # 2026-11-03 (NEXO-de2): +2 de tipado en el bloque TYPE_CHECKING (un
    # comentario y la declaracion de _prepare_initial_messages, metodo aportado
    # por turn_model_flow.py) que a4d7e2d5 anadio para que pyright resuelva el
    # mixin hermano. No es logica ni una responsabilidad nueva: sin margen.
    "nexo/response_cycle_flow.py": 1390,
    "nexo/runtime/execution.py": 831,
    "nexo/runtime/lifecycle.py": 980,
    # 2026-10-03 (F1.12): hotspots del bridge y del caller de modelos, que el
    # rebuild del Desktop va a tocar. Techo = LOC actual + ~5%; multiplexer.py
    # incluye el presupuesto del registro de handlers (F2.12, +22 lineas).
    "nexo/bridge/multiplexer.py": 1880,
    "nexo/bridge/session.py": 2120,
    "nexo/model_caller.py": 1399,
    "nexo/conversation_attachments.py": 1399,
    "nexo/tools.py": 1349,
    "nexo/code_graph.py": 1399,
}

# Techo generico de lineas fisicas para CUALQUIER modulo del paquete. Un
# archivo nuevo (o uno no listado) no puede superarlo sin extraccion a un
# modulo auxiliar; subir este umbral exige decision documentada aqui y en
# docs/contracts/architecture-baseline.md, nunca drift silencioso.
# Los hotspots historicos conservan techos mas bajos en LOC_CEILINGS.
GENERIC_LOC_CEILING = 1500

# P7 retiro las exenciones de adjuntos, tools y grafo.
LOC_EXEMPTIONS: dict[str, int] = {}


# Informe #25 item 4: barrera estatica contra subprocess desnudo. Ratchet de los
# modulos que HOY importan subprocess (incluidos imports perezosos dentro de
# funciones): cualquier modulo NUEVO que lo importe rompe el gate y debe
# justificarse en revision (preferiblemente inyectando la ejecucion centralizada
# de shell_runner/execution_isolation en su lugar). Reducir la lista es mejora.
SUBPROCESS_IMPORT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "nexo.agent_action_commands",
        "nexo.agent_action_diagnostics",
        "nexo.attachment_semantics",
        "nexo.beta_readiness",
        "nexo.command_execution",
        "nexo.commands.mission_commands",
        "nexo.execution_isolation",
        "nexo.extras.document_conversion",
        "nexo.extras.universal_file_extraction",
        "nexo.git_workflow",
        "nexo.lsp.diagnostics",
        "nexo.lsp.multilang",
        "nexo.mcp_client",
        "nexo.process_manager",
        "nexo.sandbox_session",
        "nexo.shell_runner",
    }
)


def _module_name(path: Path) -> str:
    relative = path.relative_to(ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_relative(module: str, level: int, target: str, *, is_package: bool) -> str:
    # from . import x (level=1) en nexo/runtime/foo.py -> nexo.runtime[.target]
    parts = module.split(".")
    if not is_package:
        parts = parts[:-1]
    if level > 1:
        parts = parts[: len(parts) - (level - 1)]
    if target:
        parts = [*parts, target]
    return ".".join(parts)


def _top_level_imports(path: Path, module: str, known: set[str]) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    is_package = path.name == "__init__.py"
    found: set[str] = set()
    for node in _module_load_imports(tree.body):
        candidates: list[str] = []
        if isinstance(node, ast.Import):
            candidates.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative(module, node.level, node.module or "", is_package=is_package)
                candidates.append(base)
                candidates.extend(f"{base}.{alias.name}" for alias in node.names)
            elif node.module:
                candidates.append(node.module)
                candidates.extend(f"{node.module}.{alias.name}" for alias in node.names)
        for candidate in candidates:
            # Recorta al modulo conocido mas largo (import de simbolo vs submodulo).
            parts = candidate.split(".")
            for cut in range(len(parts), 0, -1):
                name = ".".join(parts[:cut])
                if name in known and name != module:
                    found.add(name)
                    break
    return found


def _is_type_checking_test(test: ast.expr) -> bool:
    # Reconoce `if TYPE_CHECKING:` y `if typing.TYPE_CHECKING:`. Esas ramas NO
    # se ejecutan al importar, asi que sus imports no crean ciclos runtime.
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _module_load_imports(body: list[ast.stmt]):
    # Rinde TODOS los import/from que se ejecutan al cargar el modulo, no solo los
    # hijos directos: tambien los anidados en try/except/else/finally, if runtime,
    # with, for y while (patron real del repo, p.ej. `try: import ...`). NO desciende
    # a cuerpos de funcion/clase (imports perezosos deliberados para romper ciclos)
    # ni a ramas `if TYPE_CHECKING` (no se ejecutan en runtime).
    for node in body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        elif isinstance(node, ast.If):
            if _is_type_checking_test(node.test):
                yield from _module_load_imports(node.orelse)
            else:
                yield from _module_load_imports(node.body)
                yield from _module_load_imports(node.orelse)
        elif isinstance(node, ast.Try):
            yield from _module_load_imports(node.body)
            for handler in node.handlers:
                yield from _module_load_imports(handler.body)
            yield from _module_load_imports(node.orelse)
            yield from _module_load_imports(node.finalbody)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            yield from _module_load_imports(node.body)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            yield from _module_load_imports(node.body)
            yield from _module_load_imports(node.orelse)


def build_import_graph() -> dict[str, set[str]]:
    files = {_module_name(path): path for path in sorted(PACKAGE_DIR.rglob("*.py")) if "__pycache__" not in path.parts}
    known = set(files)
    return {module: _top_level_imports(path, module, known) for module, path in files.items()}


def strongly_connected_components(graph: dict[str, set[str]]) -> list[frozenset[str]]:
    # Tarjan iterativo (sin recursion: el grafo supera el limite de stack).
    index_counter = 0
    index: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: list[frozenset[str]] = []

    for root in graph:
        if root in index:
            continue
        work: list[tuple[str, list[str]]] = [(root, sorted(graph.get(root, ())))]
        index[root] = lowlink[root] = index_counter
        index_counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            while children:
                child = children.pop(0)
                if child not in index:
                    index[child] = lowlink[child] = index_counter
                    index_counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, sorted(graph.get(child, ()))))
                    advanced = True
                    break
                if child in on_stack:
                    lowlink[node] = min(lowlink[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index[node]:
                component: set[str] = set()
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.add(member)
                    if member == node:
                        break
                if len(component) > 1:
                    result.append(frozenset(component))
    return result


def check_cycles() -> tuple[list[str], list[str]]:
    errors: list[str] = []
    infos: list[str] = []
    current = set(strongly_connected_components(build_import_graph()))
    allowed = set(ALLOWED_CYCLES)
    for cycle in sorted(current - allowed, key=sorted):
        errors.append("Ciclo de import nuevo o crecido: " + " <-> ".join(sorted(cycle)))
    for cycle in sorted(allowed - current, key=sorted):
        infos.append(
            "Ciclo de la baseline ya no existe (puede retirarse de ALLOWED_CYCLES): " + " <-> ".join(sorted(cycle))
        )
    return errors, infos


def check_loc() -> tuple[list[str], list[str]]:
    errors: list[str] = []
    infos: list[str] = []
    for rel_path, ceiling in sorted(LOC_CEILINGS.items()):
        path = ROOT / rel_path
        if not path.exists():
            # Error, no info: un renombre o movimiento desactivaria el techo en
            # silencio. Hay que actualizar la ruta o retirarla del ratchet.
            errors.append(f"Hotspot con techo pero inexistente (actualizar o retirar del ratchet): {rel_path}")
            continue
        actual = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        if actual > ceiling:
            errors.append(f"Hotspot supero su techo de LOC: {rel_path} = {actual} > {ceiling}")
    for rel_path, cap in sorted(LOC_EXEMPTIONS.items()):
        path = ROOT / rel_path
        if not path.exists():
            # Error, no info: mismo criterio que un hotspot inexistente, un
            # renombre no puede desactivar la exencion en silencio.
            errors.append(f"Exencion con cap pero inexistente (actualizar o retirar del ratchet): {rel_path}")
            continue
        actual = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        if actual > cap:
            errors.append(f"Modulo exento supero su cap de LOC: {rel_path} = {actual} > {cap}")
        elif actual <= GENERIC_LOC_CEILING:
            infos.append(f"Exencion ya bajo del techo generico (retirar de LOC_EXEMPTIONS): {rel_path} = {actual}")
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel_path = path.relative_to(ROOT).as_posix()
        if rel_path in LOC_CEILINGS or rel_path in LOC_EXEMPTIONS:
            continue
        actual = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        if actual > GENERIC_LOC_CEILING:
            errors.append(
                f"Modulo supera el techo generico de LOC: {rel_path} = {actual} > {GENERIC_LOC_CEILING}. "
                "Extraer codigo a un modulo auxiliar o documentar una exencion justificada."
            )
    return errors, infos


def _imports_subprocess(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == "subprocess" or alias.name.startswith("subprocess.") for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "subprocess" or module.startswith("subprocess."):
                return True
    return False


def check_subprocess_imports() -> tuple[list[str], list[str]]:
    errors: list[str] = []
    infos: list[str] = []
    current: set[str] = set()
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        module = _module_name(path)
        if _imports_subprocess(path):
            current.add(module)
    for module in sorted(current - SUBPROCESS_IMPORT_ALLOWLIST):
        errors.append(f"import subprocess fuera del allowlist de ejecucion centralizada (informe #25 item 4): {module}")
    for module in sorted(SUBPROCESS_IMPORT_ALLOWLIST - current):
        infos.append(f"Modulo del allowlist ya no importa subprocess (retirar del ratchet): {module}")
    return errors, infos


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="Inventario actual (ciclos y LOC de hotspots)")
    args = parser.parse_args()

    if args.list:
        cycles = strongly_connected_components(build_import_graph())
        print(f"Ciclos module-level actuales: {len(cycles)}")
        for cycle in sorted(cycles, key=sorted):
            print("  " + " <-> ".join(sorted(cycle)))
        for rel_path in sorted(LOC_CEILINGS) or []:
            path = ROOT / rel_path
            if path.exists():
                actual = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
                print(f"LOC {rel_path}: {actual} (techo {LOC_CEILINGS[rel_path]})")
        for rel_path in sorted(LOC_EXEMPTIONS):
            path = ROOT / rel_path
            if path.exists():
                actual = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
                print(f"LOC {rel_path}: {actual} (cap exencion {LOC_EXEMPTIONS[rel_path]})")
        return 0

    cycle_errors, cycle_infos = check_cycles()
    loc_errors, loc_infos = check_loc()
    subprocess_errors, subprocess_infos = check_subprocess_imports()
    for info in (*cycle_infos, *loc_infos, *subprocess_infos):
        print(f"[info] {info}")
    errors = [*cycle_errors, *loc_errors, *subprocess_errors]
    for error in errors:
        print(f"[x] {error}")
    if errors:
        print("Gate de arquitectura: FAIL")
        return 1
    print(
        "Gate de arquitectura: OK (sin ciclos nuevos; hotspots dentro de techo; "
        "modulos dentro del techo generico; subprocess solo en allowlist)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
