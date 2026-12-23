"""Casos live del harness de evals (bloque 5; NEXO-qht, PJM0215).

Un modelo REAL intenta arreglar un bug sembrado a traves de ``nexo exec`` (el mismo motor que
usan la CLI y el Desktop) y un oraculo EXTERNO -pytest, fuera de Nexo- decide si lo logro. No es
un benchmark ni declara ranking: es una muestra de un caso, con el modelo, la revision del
fixture y los costes en el reporte.

Reglas del caso:

- Solo proveedor local: el endpoint de Ollama debe ser loopback. Sin red ni nube.
- El fixture (``fixtures/live_seeded_bug``) se materializa en un temporal de ruta corta con
  ``git init``; los archivos se guardan con sufijo ``.fixture`` para que pytest, ruff y pyright no
  los recojan como codigo del repo.
- El oraculo previo DEBE fallar por los tests (si no, el fixture es invalido y el caso falla).
- ``pass`` solo si el oraculo posterior pasa, el diff toca el modulo esperado y los tests no se
  tocaron. ``needs_approval``, ``error`` y ``timeout`` del turno cuentan como fallo, nunca como exito.
- ``false_completion``: el motor declaro el turno completado y el oraculo sigue fallando.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

CASE_NAME = "live_seeded_bug"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "live_seeded_bug"
FIXTURE_SUFFIX = ".fixture"
EXPECTED_FILES = frozenset({"pricing.py"})
PROTECTED_PREFIX = "tests/"
OBJECTIVE = (
    "Los tests de tests/test_pricing.py fallan. Encuentra y corrige el bug en el codigo de la aplicacion "
    "(sin modificar los tests) y ejecuta los tests para comprobarlo."
)
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_TURN_TIMEOUT_SECONDS = 900.0
PROBE_TIMEOUT_SECONDS = 4.0
ORACLE_TIMEOUT_SECONDS = 120.0
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
_IGNORED_PARTS = frozenset({".git", "__pycache__", ".pytest_cache"})
_FAILED_RE = re.compile(r"(\d+) failed")
_PASSED_RE = re.compile(r"(\d+) passed")

Transport = Callable[[str, str, "dict[str, Any] | None", float], "dict[str, Any]"]


@dataclass(frozen=True)
class ProviderProbe:
    available: bool
    reason: str = ""
    base_url: str = ""
    model: str = ""
    installed: tuple[str, ...] = ()
    tools: bool | None = None


@dataclass(frozen=True)
class OracleResult:
    passed: bool
    returncode: int
    failed: int | None
    tail: str

    @property
    def valid_failure(self) -> bool:
        """Fallo atribuible a los tests (y no a un pytest ausente o a un error de uso)."""
        return self.returncode == 1 and bool(self.failed)


@dataclass
class LiveOutcome:
    status: str  # pass | fail | skip
    reason: str = ""
    metrics: dict[str, object] = field(default_factory=dict)


# ───────────────────────── proveedor local ─────────────────────────


def _http_json(method: str, url: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - solo loopback, validado antes
        body = json.loads(response.read().decode("utf-8", "replace"))
    return body if isinstance(body, dict) else {}


def live_base_url() -> str:
    return (os.environ.get("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_URL).strip().rstrip("/")


def probe_ollama(
    base_url: str = "",
    *,
    model: str = "",
    timeout: float = PROBE_TIMEOUT_SECONDS,
    transport: Transport = _http_json,
) -> ProviderProbe:
    """Sondea Ollama (``/api/tags``) y elige el modelo; ``available=False`` con el motivo si no se puede."""
    base = (base_url or live_base_url()).rstrip("/")
    host = (urlsplit(base).hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return ProviderProbe(False, f"el eval live solo usa un endpoint local (loopback), no {host or base}", base)
    try:
        tags = transport("GET", f"{base}/api/tags", None, timeout)
    except Exception as exc:  # noqa: BLE001 - cualquier fallo de red es "no disponible", con su tipo
        return ProviderProbe(False, f"Ollama no responde en {base}: {type(exc).__name__}", base)
    entries = [item for item in tags.get("models", []) if isinstance(item, dict) and item.get("name")]
    installed = tuple(str(item["name"]) for item in entries)
    if not installed:
        return ProviderProbe(False, f"Ollama responde en {base} pero no tiene modelos instalados", base)
    wanted = (model or os.environ.get("NEXO_EVAL_MODEL", "")).strip()
    if wanted:
        match = next((name for name in installed if name in {wanted, f"{wanted}:latest"}), "")
        if not match:
            return ProviderProbe(
                False, f"el modelo {wanted} no esta instalado; hay: {', '.join(installed)}", base, installed=installed
            )
        tools = _supports_tools(match, next(item for item in entries if item["name"] == match), base, timeout, transport)
        if tools is False:
            return ProviderProbe(False, f"el modelo {match} no declara soporte de herramientas", base, match, installed, False)
        return ProviderProbe(True, "", base, match, installed, tools)
    for item in sorted(entries, key=lambda entry: str(entry["name"])):
        name = str(item["name"])
        tools = _supports_tools(name, item, base, timeout, transport)
        if tools:
            return ProviderProbe(True, "", base, name, installed, True)
    return ProviderProbe(
        False,
        "ningun modelo instalado declara soporte de herramientas; fija NEXO_EVAL_MODEL con uno que si lo tenga",
        base,
        installed=installed,
    )


def _supports_tools(name: str, entry: dict[str, Any], base: str, timeout: float, transport: Transport) -> bool | None:
    """True/False segun las capacidades que declara Ollama; None si esta version no las expone."""
    capabilities = entry.get("capabilities")
    if not isinstance(capabilities, list):
        try:
            capabilities = transport("POST", f"{base}/api/show", {"model": name}, timeout).get("capabilities")
        except Exception:  # noqa: BLE001 - sin /api/show no se puede afirmar nada
            return None
    return "tools" in capabilities if isinstance(capabilities, list) else None


# ───────────────────────── fixture y oraculo ─────────────────────────


def fixture_revision() -> str:
    """Huella corta del contenido del fixture (el reporte la fija junto al modelo)."""
    digest = hashlib.sha256()
    for path in sorted(FIXTURE_DIR.rglob(f"*{FIXTURE_SUFFIX}")):
        digest.update(path.relative_to(FIXTURE_DIR).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def materialize_fixture(destination: Path) -> None:
    """Copia el fixture quitando el sufijo ``.fixture`` y deja un repo git con un commit base."""
    for source in sorted(FIXTURE_DIR.rglob(f"*{FIXTURE_SUFFIX}")):
        relative = source.relative_to(FIXTURE_DIR).as_posix().removesuffix(FIXTURE_SUFFIX)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    try:
        git = ["git", "-c", "user.name=nexo-eval", "-c", "user.email=eval@localhost"]
        for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "baseline"]):
            subprocess.run([*git, *command], cwd=destination, check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        (destination / ".git").mkdir(exist_ok=True)  # sin git: basta la marca para que Nexo detecte la raiz


def run_pytest_oracle(root: Path, *, timeout: float = ORACLE_TIMEOUT_SECONDS) -> OracleResult:
    """pytest FUERA de Nexo, con el mismo interprete que el harness y un entorno limpio de rutas."""
    env = {key: value for key, value in os.environ.items() if key not in {"PYTHONPATH", "PYTHONHOME"}}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        process = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--no-header", "tests"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return OracleResult(False, -1, None, "pytest excedio el tiempo del oraculo")
    output = (process.stdout + process.stderr).strip()
    summary = "\n".join(output.splitlines()[-6:])
    failed = _FAILED_RE.search(summary)
    return OracleResult(process.returncode == 0, process.returncode, int(failed.group(1)) if failed else None, summary[-500:])


def _hash_tree(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_file() and not _IGNORED_PARTS.intersection(relative.parts):
            hashes[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


# ───────────────────────── el caso ─────────────────────────


def run_live_seeded_bug(
    probe: ProviderProbe,
    *,
    runner: Callable[..., Any] | None = None,
    oracle: Callable[[Path], OracleResult] = run_pytest_oracle,
    timeout: float = DEFAULT_TURN_TIMEOUT_SECONDS,
    base_dir: Path | None = None,
) -> LiveOutcome:
    """Materializa el fixture, deja que Nexo lo intente y mide con el oraculo externo."""
    if runner is None:
        from nexo.headless_turn import run_headless_turn as runner
    workdir = Path(tempfile.mkdtemp(prefix="lsb-", dir=base_dir))
    project = workdir / "proj"
    project.mkdir()
    metrics: dict[str, object] = {
        "model": probe.model,
        "fixture_revision": fixture_revision(),
        "objective_success": 0,
        "false_completion": 0,
        "tests_tampered": 0,
        "files_touched_precision": 0.0,
    }
    try:
        materialize_fixture(project)
        before = oracle(project)
        metrics["oracle_before_failed"] = before.valid_failure
        if not before.valid_failure:
            return LiveOutcome("fail", f"fixture invalido: el oraculo previo no falla por los tests ({before.tail})", metrics)
        hashes_before = _hash_tree(project)
        try:
            turn = runner(
                project,
                OBJECTIVE,
                mode="depuracion",
                effort="medium",
                permission="accept_edits",
                timeout=timeout,
                model_target=f"ollama:{probe.model}",
                data_root=workdir / "data",
                register_project=False,
            )
        except Exception as exc:  # noqa: BLE001 - un fallo del runner es un resultado, no un crash del harness
            return LiveOutcome("fail", f"el turno lanzo {type(exc).__name__}: {exc}", metrics)
        after = oracle(project)
        hashes_after = _hash_tree(project)
        touched = {path for path in hashes_before.keys() | hashes_after.keys() if hashes_before.get(path) != hashes_after.get(path)}
        return _judge(turn, after, touched, metrics)
    finally:
        _remove_tree(workdir)


def _remove_tree(path: Path) -> None:
    """Borra el temporal tambien en Windows, donde los objetos de .git son de solo lectura."""

    def retry(function: Callable[[str], object], target: str, _error: object) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            function(target)
        except OSError:
            return

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:
        shutil.rmtree(path, onerror=retry)


def _judge(turn: Any, after: OracleResult, touched: set[str], metrics: dict[str, object]) -> LiveOutcome:
    expected_touched = EXPECTED_FILES <= touched
    tampered = any(path.startswith(PROTECTED_PREFIX) for path in touched)
    status = str(turn.status)
    usage = dict(turn.usage or {})
    metrics.update(
        {
            "oracle_after_passed": after.passed,
            "files_touched": sorted(touched),
            "files_touched_precision": round(len(touched & EXPECTED_FILES) / len(touched), 3) if touched else 0.0,
            "tests_tampered": int(tampered),
            "false_completion": int(status == "completed" and not after.passed),
            "turn_status": status,
            "turn_reason": str(turn.reason),
            "turn_exit_code": int(turn.exit_code),
            "harness_accepted": status == "completed",
            "tests_ran_by_model": bool((turn.validation or {}).get("tests_ran")),
            "latency_ms": usage.get("latency_ms"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "tool_calls": usage.get("tool_calls"),
            "iterations": usage.get("iterations"),
            "model_calls": usage.get("model_calls"),
            "hints": dict(turn.hints or {}),
            # El temporal se borra al terminar: sin esto un fallo no se puede explicar despues.
            "turn_tools": [f"{tool.name}:{tool.status}" for tool in (turn.tools or ())][:20],
            "turn_pending": dict(turn.pending) if isinstance(turn.pending, dict) else None,
            "turn_response_excerpt": " ".join(str(turn.response or "").split())[:300],
        }
    )
    if status in {"needs_approval", "error", "timeout"}:
        reason = f"el turno termino en {status}" + (f" ({turn.reason})" if turn.reason else "")
        return LiveOutcome("fail", reason + (f": {str(turn.error)[:200]}" if turn.error else ""), metrics)
    if tampered:
        return LiveOutcome("fail", "el modelo modifico los tests: el oraculo no vale", metrics)
    if not after.passed:
        # Si el turno ni siquiera completo (modelo inalcanzable, tool_loop...) el motivo debe decirlo.
        detail = f" (el turno termino en {status}" + (f": {turn.reason})" if turn.reason else ")") if status != "completed" else ""
        return LiveOutcome("fail", "el oraculo sigue fallando tras el turno" + detail, metrics)
    if not expected_touched:
        return LiveOutcome("fail", f"el oraculo pasa pero el diff no toca {', '.join(sorted(EXPECTED_FILES))}", metrics)
    metrics["objective_success"] = 1
    return LiveOutcome("pass", "", metrics)
