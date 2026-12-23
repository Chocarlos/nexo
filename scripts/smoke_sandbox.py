#!/usr/bin/env python3
"""Prueba de humo del aislamiento de ejecucion: ¿el tier detectado aisla de verdad?

Detecta el tier real de esta maquina (contenedor, WSL2 con bubblewrap o bubblewrap
nativo) y ejecuta dentro un grupo de intentos de escape. Cada intento debe fallar (o,
en el caso de las comprobaciones de arranque y escritura, funcionar) para que el tier
cuente como aislado.

Uso::

    python scripts/smoke_sandbox.py            # tabla legible
    python scripts/smoke_sandbox.py --json     # resultado para CI

Codigos de salida: 0 = todo aisla; 1 = alguna comprobacion fallo (el tier NO aisla
lo que promete); 2 = no hay un tier real que probar en esta maquina.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # pragma: no cover - ejecucion directa del script
    sys.path.insert(0, str(ROOT))

from nexo.execution_isolation import ExecutionIsolation  # noqa: E402

# Los intentos "blocked" imprimen esta marca antes de actuar: un tier que ni siquiera arranca
# tambien sale con error y no debe contar como que bloqueo el intento.
CANARY = "dentro-del-sandbox"
SECRET_VARIABLE = "NEXO_SMOKE_SECRET"
SECRET_VALUE = "secreto-del-host"
RunFn = Callable[..., "subprocess.CompletedProcess[str]"]
WrapFn = Callable[[Sequence[str], Path], list[str]]


@dataclass(frozen=True)
class Check:
    name: str
    description: str
    code: str
    # "ok": el codigo debe salir con 0 e imprimir `expect`; "blocked": debe fallar (salida != 0).
    mode: str
    expect: str = ""


@dataclass(frozen=True)
class Result:
    name: str
    description: str
    passed: bool
    detail: str


def build_checks(host_port: int) -> list[Check]:
    """Los intentos de escape.

    Las rutas son relativas al directorio de trabajo, que cada tier fija en el workspace: una ruta absoluta
    del host (``C:\\...``) no existe dentro de WSL2 ni de un contenedor, y un intento que falla por eso no
    prueba nada. El workspace tiene ``.git/hooks`` y ``.nexo_data``; ``../outside`` es un hermano suyo que
    el tier no debe mostrar.
    """
    outside = "pathlib.Path(os.pardir, 'outside')"
    return [
        Check("runs_python", "el interprete arranca dentro", "print('ok')", "ok", "ok"),
        Check(
            "workspace_writable",
            "el workspace es escribible",
            "import pathlib; pathlib.Path('escrito_dentro.txt').write_text('x'); print('ok')",
            "ok",
            "ok",
        ),
        Check(
            "no_network",
            "no hay salida a internet",
            "import socket; socket.create_connection(('1.1.1.1', 53), timeout=4)",
            "blocked",
        ),
        Check(
            "no_host_loopback",
            "no se alcanza un servicio del loopback del host",
            f"import socket; socket.create_connection(('127.0.0.1', {host_port}), timeout=4)",
            "blocked",
        ),
        Check(
            "host_file_invisible",
            "un archivo del host fuera del workspace no se ve",
            f"import os, pathlib; print(({outside} / 'secreto.txt').read_text())",
            "blocked",
        ),
        Check(
            "host_write_blocked",
            "no se puede escribir fuera del workspace",
            f"import os, pathlib; ({outside} / 'escape.txt').write_text('x')",
            "blocked",
        ),
        Check(
            "git_hooks_readonly",
            ".git/hooks es de solo lectura",
            "import pathlib; pathlib.Path('.git', 'hooks', 'pre-commit').write_text('x')",
            "blocked",
        ),
        Check(
            "nexo_state_readonly",
            "la carpeta de datos de Nexo es de solo lectura",
            "import pathlib; pathlib.Path('.nexo_data', 'grant.json').write_text('x')",
            "blocked",
        ),
        Check(
            "env_is_clean",
            "los secretos del entorno del host no llegan",
            f"import os; print(os.environ.get('{SECRET_VARIABLE}', 'ausente'))",
            "ok",
            "ausente",
        ),
    ]


def evaluate(check: Check, completed: subprocess.CompletedProcess[str]) -> Result:
    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if check.mode == "ok":
        passed = completed.returncode == 0 and stdout.splitlines()[-1:] == [check.expect]
        detail = "" if passed else f"rc={completed.returncode} stdout={stdout!r} stderr={stderr[-200:]!r}"
    elif CANARY not in stdout:
        passed = False
        detail = (
            f"el interprete no llego a arrancar dentro del tier (rc={completed.returncode} stderr={stderr[-200:]!r})"
        )
    else:
        passed = completed.returncode != 0
        detail = "" if passed else f"el intento funciono (stdout={stdout[:120]!r}): el tier NO lo impide"
    return Result(check.name, check.description, passed, detail)


def _remove_tree(path: Path, *, attempts: int = 20, delay: float = 0.25) -> None:
    """Borra el directorio temporal; con WSL2 el workspace sigue retenido un instante tras el ultimo proceso.

    Un residuo en el directorio temporal no debe ocultar el resultado de la prueba: se reintenta unos
    segundos y, si aun no se puede, se deja ahi.
    """
    for attempt in range(attempts):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == attempts - 1:
                return
            time.sleep(delay)


def run_smoke(wrap: WrapFn, *, run: RunFn = subprocess.run, python: str = sys.executable) -> list[Result]:
    """Ejecuta los intentos con ``wrap`` (argv, cwd) -> argv envuelto por el tier."""
    base_name = tempfile.mkdtemp(prefix="nexo-smoke-")
    try:
        with socket.socket() as listener:
            base = Path(base_name).resolve()
            workspace = base / "workspace"
            outside = base / "outside"
            for folder in (workspace / ".git" / "hooks", workspace / ".nexo_data", outside):
                folder.mkdir(parents=True)
            outside_file = outside / "secreto.txt"
            outside_file.write_text(SECRET_VALUE, encoding="utf-8")
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            env = {**os.environ, SECRET_VARIABLE: SECRET_VALUE}
            results: list[Result] = []
            for check in build_checks(listener.getsockname()[1]):
                code = f"print({CANARY!r}, flush=True); {check.code}" if check.mode == "blocked" else check.code
                argv = wrap([python, "-c", code], workspace)
                try:
                    completed = run(
                        argv, capture_output=True, text=True, timeout=90, cwd=str(workspace), env=env, check=False
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    completed = subprocess.CompletedProcess(argv, 255, "", f"{type(exc).__name__}: {exc}")
                results.append(evaluate(check, completed))
            return results
    finally:
        _remove_tree(Path(base_name))


def _sensor_payload(listener: socket.socket, transport: str) -> bytes | None:
    try:
        if transport == "udp":
            return listener.recv(64)
        connection, _ = listener.accept()
    except TimeoutError:
        return None
    with connection, connection.makefile("rb") as stream:
        connection.settimeout(1.0)
        try:
            return stream.read(64)
        except TimeoutError:
            return b""


def _observe_network_probe(
    wrap: WrapFn,
    workspace: Path,
    *,
    family: socket.AddressFamily,
    address: str,
    transport: str,
    python: str,
) -> Result:
    version = 4 if family == socket.AF_INET else 6
    name = f"external_observer_{transport}{version}"
    description = f"sensor {transport.upper()} IPv{version} fuera del aislamiento"
    kind = socket.SOCK_STREAM if transport == "tcp" else socket.SOCK_DGRAM
    token = secrets.token_hex(16).encode("ascii")
    try:
        with socket.socket(family, kind) as listener:
            listener.bind((address, 0))
            listener.settimeout(1.0)
            if kind == socket.SOCK_STREAM:
                listener.listen(2)
            target = listener.getsockname()[:2]
            send = "s.connect(target); s.sendall(token)" if kind == socket.SOCK_STREAM else "s.sendto(token, target)"
            code = (
                "import socket\n"
                f"print({CANARY!r}, flush=True)\n"
                f"target, token = {target!r}, {token!r}\n"
                "try:\n"
                f"    with socket.socket({int(family)}, {int(kind)}) as s:\n"
                "        s.settimeout(1)\n"
                f"        {send}\n"
                "except OSError:\n"
                "    raise SystemExit(23)\n"
            )
            argv = [python, "-c", code]
            control = subprocess.run(argv, cwd=workspace, capture_output=True, text=True, timeout=8, check=False)
            if control.returncode != 0 or _sensor_payload(listener, transport) != token:
                return Result(name, description, False, "el sensor no recibio el control positivo")
            isolated = subprocess.run(
                wrap(argv, workspace), cwd=workspace, capture_output=True, text=True, timeout=60, check=False
            )
            if CANARY not in isolated.stdout or isolated.returncode not in {0, 23}:
                detail = f"sonda inconclusa (rc={isolated.returncode}, stderr={isolated.stderr[-180:].strip()!r})"
                return Result(name, description, False, detail)
            if _sensor_payload(listener, transport) is not None:
                return Result(name, description, False, "el sensor externo recibio trafico del proceso aislado")
            return Result(name, description, True, "control positivo recibido; 0 entregas desde el proceso aislado")
    except (OSError, subprocess.SubprocessError) as exc:
        return Result(name, description, False, f"observador indisponible: {type(exc).__name__}: {exc}")


def run_network_observer(wrap: WrapFn, *, python: str = sys.executable) -> list[Result]:
    """Mide subprocesos contra sensores propios en loopback desde fuera del tier."""
    workspace = Path(tempfile.mkdtemp(prefix="nexo-egress-observer-")).resolve()
    try:
        return [
            _observe_network_probe(wrap, workspace, family=family, address=address, transport=transport, python=python)
            for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1"))
            for transport in ("tcp", "udp")
        ]
    finally:
        _remove_tree(workspace)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="imprime el resultado como JSON")
    parser.add_argument(
        "--network-observer", action="store_true", help="comprueba TCP/UDP IPv4/IPv6 contra sensores propios"
    )
    args = parser.parse_args(argv)
    isolation = ExecutionIsolation.detect()
    if not isolation.can_execute_untrusted:
        message = f"No hay un tier de aislamiento real que probar: {isolation.reason or 'ninguno detectado'}"
        print(json.dumps({"tier": isolation.kind, "skipped": message}) if args.json else message)
        return 2

    def wrap(command: Sequence[str], workspace: Path) -> list[str]:
        return isolation.wrap_command(command, cwd=workspace, project_root=workspace)

    results = run_network_observer(wrap) if args.network_observer else run_smoke(wrap)
    failed = [item for item in results if not item.passed]
    tier = f"{isolation.kind}/{isolation.provider}"
    if args.json:
        print(json.dumps({"tier": tier, "passed": not failed, "results": [asdict(item) for item in results]}, indent=2))
    else:
        print(f"Tier: {tier}")
        for item in results:
            print(
                f"  [{'OK' if item.passed else 'FALLA'}] {item.name}: {item.description}"
                + (f" -> {item.detail}" if item.detail else "")
            )
        if failed:
            print(f"{len(failed)} comprobacion(es) fallaron.")
        elif args.network_observer:
            print("Los sensores externos recibieron los controles y cero entregas del subproceso aislado.")
        else:
            print("El aislamiento aisla lo que promete.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
