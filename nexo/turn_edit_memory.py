"""Memoria operativa alimentada desde el bucle de tools del turno (Plus 2, parte 2c).

``OperationalMemory`` solo aprendia de las misiones; en un chat normal el pie de
"fallos previos del archivo" casi nunca tendria datos. Este modulo cierra el hueco
con una heuristica deliberadamente simple y de baja confianza:

- una escritura con exito anota el "ultimo archivo escrito" de la conversacion;
- si ``run_tests`` falla despues, el fallo se atribuye a ese archivo
  (``record_failure`` con la firma redactada de la primera prueba fallida);
- si luego ``run_tests`` pasa, se registra la reparacion (``record_repair``).

Una sola sesion nunca vuelve "estable" un patron: la confianza inicial de
``record_failure`` solo cruza el umbral si el mismo fallo se repite. El estado
vive en el registry (``TurnEditTracker``), acotado y con lock. Fail-open: nada de
esto altera ni retrasa la tool. ``NEXO_TURN_OPERATIONAL_MEMORY=0`` apaga toda
escritura en la memoria.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nexo.operational_memory import OperationalMemory

ENV_SWITCH = "NEXO_TURN_OPERATIONAL_MEMORY"
# Solo el chat y los subagentes: las misiones ya alimentan la memoria desde su ciclo de vida.
TURN_MEMORY_SOURCES = frozenset({"turn_tool_loop", "subagent"})
TEST_TOOLS = frozenset({"run_tests", "run_relevant_tests"})
SOURCE_LABEL = "turn_loop"
CHANGE_TYPE = "turn_edit"

_MAX_CONVERSATIONS = 16
_MAX_PENDING = 8
# Una escritura mas vieja que esto ya no explica un fallo de tests.
_WRITE_TTL_SECONDS = 900.0
# pytest/unittest: 1 = hubo pruebas fallidas; 2-5 son interrupcion, error interno, uso o nada que correr.
_TESTS_FAILED_EXIT_CODE = 1
_SIGNATURE_PATTERNS = (
    re.compile(r"^FAILED\s+(.+)$", re.MULTILINE),  # resumen corto de pytest
    re.compile(r"^E\s+(.+)$", re.MULTILINE),  # detalle del error en pytest
    re.compile(r"^(?:FAIL|ERROR):\s+(.+)$", re.MULTILINE),  # unittest
)
_TEST_PATH_PARTS = frozenset({"test", "tests", "__tests__", "spec", "specs"})


def enabled() -> bool:
    """False con ``NEXO_TURN_OPERATIONAL_MEMORY=0|false|no|off``."""
    return os.environ.get(ENV_SWITCH, "1").strip().lower() not in {"0", "false", "no", "off"}


def is_test_path(path: str) -> bool:
    """Heuristica por ruta: carpeta de tests, ``test_x.py``, ``x_test.py``, ``x.test.ts``, ``x.spec.ts``."""
    normalized = path.replace("\\", "/").lower()
    parts = normalized.split("/")
    name = parts[-1]
    return (
        any(part in _TEST_PATH_PARTS for part in parts[:-1])
        or name.startswith("test_")
        or name.endswith(("_test.py", ".test.ts", ".test.tsx", ".test.js", ".test.jsx", ".spec.ts", ".spec.js"))
    )


def failure_signature(output: str) -> str:
    """Firma corta de la primera prueba fallida en la salida de ``run_tests``."""
    for pattern in _SIGNATURE_PATTERNS:
        match = pattern.search(output)
        if match is not None:
            return " ".join(match.group(1).split())[:240]
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return " ".join(lines[-1].split())[:240] if lines else "pruebas fallidas"


@dataclass
class _ConversationEdits:
    last_written: str = ""
    written_at: float = 0.0
    # ruta -> firma ya registrada y aun sin reparar; evita contar dos veces el mismo fallo
    pending: dict[str, str] = field(default_factory=dict)
    # ruta -> escrituras desde el fallo (intentos de arreglo)
    attempts: dict[str, int] = field(default_factory=dict)


class TurnEditTracker:
    """Ultimo archivo escrito y fallos pendientes de reparar, por conversacion.

    Acotado (``_MAX_CONVERSATIONS`` conversaciones, ``_MAX_PENDING`` rutas) y
    protegido por un lock: el registry lo comparten el hilo del turno y los
    subagentes.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._state: OrderedDict[str, _ConversationEdits] = OrderedDict()

    def note_write(self, conversation: str, path: str) -> None:
        with self._lock:
            state = self._get(conversation)
            state.last_written = path
            state.written_at = self._clock()
            if path in state.pending:
                state.attempts[path] = state.attempts.get(path, 1) + 1

    def failed_path(self, conversation: str, signature: str) -> str:
        """Ruta a la que atribuir un fallo de tests; vacia si no hay escritura reciente
        o ese mismo fallo ya estaba registrado para ella."""
        with self._lock:
            state = self._state.get(conversation)
            if state is None or not state.last_written:
                return ""
            if self._clock() - state.written_at > _WRITE_TTL_SECONDS:
                return ""
            path = state.last_written
            if state.pending.get(path) == signature:
                return ""
            if path not in state.pending and len(state.pending) >= _MAX_PENDING:
                return ""
            state.pending[path] = signature
            state.attempts.setdefault(path, 1)
            return path

    def passed(self, conversation: str) -> list[tuple[str, int]]:
        """Reparaciones (ruta, intentos) que cierra una corrida de tests en verde. Reinicia el ciclo."""
        with self._lock:
            state = self._state.get(conversation)
            if state is None:
                return []
            repaired = [(path, state.attempts.get(path, 1)) for path in state.pending]
            state.pending.clear()
            state.attempts.clear()
            state.last_written = ""
            return repaired

    def _get(self, conversation: str) -> _ConversationEdits:
        state = self._state.get(conversation)
        if state is None:
            state = self._state[conversation] = _ConversationEdits()
            while len(self._state) > _MAX_CONVERSATIONS:
                self._state.popitem(last=False)
        else:
            self._state.move_to_end(conversation)
        return state


def record_test_outcome(
    memory: OperationalMemory,
    tracker: TurnEditTracker,
    conversation: str,
    *,
    status: str,
    returncode: object,
    output: str,
    skipped: bool,
) -> None:
    """Fallo de tests tras una escritura -> ``record_failure``; verde tras un fallo -> ``record_repair``."""
    if skipped:
        return
    if status == "failed" and returncode == _TESTS_FAILED_EXIT_CODE:
        signature = failure_signature(output)
        path = tracker.failed_path(conversation, signature)
        if path:
            memory.record_failure(module_path=path, error_signature=signature, source=SOURCE_LABEL)
    elif status == "ok":
        for path, attempts in tracker.passed(conversation):
            memory.record_repair(
                module_path=path, change_type=CHANGE_TYPE, tests_passed=True, attempts=attempts, source=SOURCE_LABEL
            )
