"""Diagnostico estructurado de fallos de tests a partir de salida REAL.

Antes de esto, el unico "diagnostico" en el runtime autonomo era texto plano
(``analyze_failure`` aliasado a RAG) o un scrape de substrings en repair_loop.
Este modulo lee la salida real de pytest/unittest y extrae, por fallo:
archivo probable, linea, tipo de error, mensaje/assertion e hipotesis de causa
raiz. Reutiliza ``TestOutputParser`` para los conteos y la lista de tests fallidos.

Es codigo puro (sin IO ni red): se le pasa la salida ya capturada por
``run_tests`` y devuelve un reporte serializable. No ejecuta nada por su cuenta,
de modo que no puede confabular un exito ni reejecutar tests por sorpresa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from nexo.test_runner.models import TestFramework, TestRunResult
from nexo.test_runner.parser import TestOutputParser

# Frame estilo traceback largo de Python: File "ruta", line N
_LONG_TB_FRAME_RE = re.compile(r'File "([^"]+)", line (\d+)')
# Frame estilo traceback corto de pytest: ruta/archivo.py:42: in funcion  /  :42: AssertionError
_SHORT_TB_FRAME_RE = re.compile(r"^(?P<file>[^\s:][^:\n]*\.py):(?P<line>\d+):", re.MULTILINE)
# Linea de error de pytest:  E   AssertionError: ...
_PYTEST_ERROR_RE = re.compile(r"^E\s{2,}(?P<body>.+)$", re.MULTILINE)
# Tipo de excepcion: AssertionError, TypeError, ModuleNotFoundError, MiError...
_ERROR_TYPE_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*(?:Error|Exception|Failure|Warning))\b")
# unittest: "ErrorType: mensaje" en la ultima linea del bloque de fallo
_EXC_LINE_RE = re.compile(r"^([A-Z][A-Za-z0-9_.]*(?:Error|Exception|Failure|Warning)):\s*(.*)$", re.MULTILINE)

_ROOT_CAUSE_HINTS: dict[str, str] = {
    "AssertionError": "valor esperado != obtenido; revisar la logica/calculo que produce el valor",
    "ModuleNotFoundError": "import faltante o nombre de modulo incorrecto",
    "ImportError": "import roto: simbolo inexistente o dependencia ausente",
    "AttributeError": "se accede a un atributo/metodo inexistente en el objeto",
    "TypeError": "tipos o firma de funcion incompatibles en la llamada",
    "NameError": "se usa un nombre no definido en el alcance",
    "KeyError": "se accede a una clave inexistente en un dict",
    "IndexError": "indice fuera de rango en una secuencia",
    "ValueError": "valor de entrada invalido para la operacion",
    "SyntaxError": "error de sintaxis: el archivo no compila",
    "IndentationError": "indentacion inconsistente en el archivo",
    "ZeroDivisionError": "division por cero; validar el denominador",
}


@dataclass(frozen=True)
class FailureDiagnosis:
    test_id: str
    probable_file: str
    probable_line: int | None
    error_type: str
    message: str
    root_cause_hypothesis: str

    def to_dict(self) -> dict[str, object]:
        return {
            "test_id": self.test_id,
            "probable_file": self.probable_file,
            "probable_line": self.probable_line,
            "error_type": self.error_type,
            "message": self.message,
            "root_cause_hypothesis": self.root_cause_hypothesis,
        }


@dataclass(frozen=True)
class TestFailureReport:
    command: str
    returncode: int
    outcome: str  # pass | fail | unknown
    passed: int
    failed: int
    errors: int
    failures: tuple[FailureDiagnosis, ...]
    raw_excerpt: str
    parse_ok: bool

    @property
    def has_failures(self) -> bool:
        return bool(self.failures) or self.outcome == "fail"

    def to_dict(self) -> dict[str, object]:
        return {
            "command": self.command,
            "returncode": self.returncode,
            "outcome": self.outcome,
            "passed": self.passed,
            "failed": self.failed,
            "errors": self.errors,
            "failures": [item.to_dict() for item in self.failures],
            "parse_ok": self.parse_ok,
        }

    def render(self, max_chars: int = 2000) -> str:
        if self.outcome == "pass":
            return f"Tests OK (returncode={self.returncode}); sin fallos que diagnosticar."
        lines = [f"Diagnostico de tests (outcome={self.outcome}, returncode={self.returncode}):"]
        if not self.failures:
            lines.append("- No se pudo aislar un fallo estructurado; revisar la salida cruda.")
        for diag in self.failures[:8]:
            loc = diag.probable_file or "?"
            if diag.probable_line:
                loc = f"{loc}:{diag.probable_line}"
            test_ref = f" [{diag.test_id}]" if diag.test_id else ""
            lines.append(f"- {diag.error_type or 'Fallo'} en {loc}{test_ref}: {diag.message}")
            lines.append(f"  hipotesis: {diag.root_cause_hypothesis}")
        rendered = "\n".join(lines)
        return rendered if len(rendered) <= max_chars else rendered[: max_chars - 16].rstrip() + "\n[truncado]"


def _root_cause_for(error_type: str, probable_file: str, probable_line: int | None) -> str:
    base = _ROOT_CAUSE_HINTS.get(error_type, "")
    if not base:
        base = "fallo no clasificado; usar el mensaje y la ubicacion para localizar la causa"
    if probable_file:
        where = probable_file if not probable_line else f"{probable_file}:{probable_line}"
        return f"{base} (foco: {where})"
    return base


def _pick_probable_frame(block: str) -> tuple[str, int | None]:
    """Elige el frame mas profundo (ultimo) del bloque de fallo como foco probable."""
    candidates: list[tuple[str, int | None]] = []
    for match in _LONG_TB_FRAME_RE.finditer(block):
        candidates.append((match.group(1).replace("\\", "/"), int(match.group(2))))
    for match in _SHORT_TB_FRAME_RE.finditer(block):
        candidates.append((match.group("file").replace("\\", "/"), int(match.group("line"))))
    if not candidates:
        return "", None
    return candidates[-1]


def _error_type_and_message(block: str) -> tuple[str, str]:
    error_type = ""
    message = ""
    pytest_errors = _PYTEST_ERROR_RE.findall(block)
    if pytest_errors:
        body = pytest_errors[-1].strip()
        type_match = _ERROR_TYPE_RE.search(body)
        if type_match:
            error_type = type_match.group(1)
            message = body.split(":", 1)[1].strip() if ":" in body else body
        else:
            # assert "desnudo" de pytest: "E   assert 4 == 5" (tipo en otra linea).
            message = body
    if not error_type:
        # unittest / traceback largo: ultima linea "ErrorType: mensaje".
        exc_matches = list(_EXC_LINE_RE.finditer(block))
        if exc_matches:
            last = exc_matches[-1]
            error_type = last.group(1).split(".")[-1]
            message = message or last.group(2).strip()
    if not error_type:
        # ultimo recurso: el tipo aparece en la linea de localizacion
        # (p. ej. "tests/test_calc.py:8: AssertionError").
        type_match = _ERROR_TYPE_RE.search(block)
        if type_match:
            error_type = type_match.group(1)
    return error_type, message[:400]


def _split_failure_blocks(text: str, failed_tests: tuple[str, ...]) -> list[tuple[str, str]]:
    """Divide la salida en bloques (test_id, texto) por marcador de fallo.

    pytest separa cada fallo con cabeceras tipo ``___ test_name ___``. Si no se
    detectan cabeceras se devuelve un unico bloque agregado.
    """
    header_re = re.compile(r"^_{3,}\s+(?P<name>.+?)\s+_{3,}$", re.MULTILINE)
    matches = list(header_re.finditer(text))
    if not matches:
        return [("", text)]
    blocks: list[tuple[str, str]] = []
    for idx, match in enumerate(matches):
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        blocks.append((match.group("name").strip(), text[start:end]))
    return blocks


def diagnose_test_output(
    *,
    stdout: str,
    stderr: str,
    command: str = "",
    returncode: int = 1,
    framework: TestFramework = TestFramework.PYTEST,
) -> TestFailureReport:
    """Convierte la salida real de un run de tests en un reporte estructurado."""
    parser = TestOutputParser()
    parsed: TestRunResult = parser.parse(
        framework=framework,
        command=command,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )
    combined = f"{stdout}\n{stderr}"
    outcome = "pass" if returncode == 0 and parsed.failed == 0 and parsed.errors == 0 else "fail"
    if returncode != 0 and parsed.total == 0 and not parsed.parse_ok:
        # No se pudo determinar nada estructural pero el proceso fallo.
        outcome = "fail"

    failures: list[FailureDiagnosis] = []
    if outcome != "pass":
        blocks = _split_failure_blocks(combined, parsed.failed_tests)
        for test_id, block in blocks:
            error_type, message = _error_type_and_message(block)
            probable_file, probable_line = _pick_probable_frame(block)
            if not (error_type or message or probable_file):
                continue
            failures.append(
                FailureDiagnosis(
                    test_id=test_id,
                    probable_file=probable_file,
                    probable_line=probable_line,
                    error_type=error_type,
                    message=message,
                    root_cause_hypothesis=_root_cause_for(error_type, probable_file, probable_line),
                )
            )
        # Si no se aislo ningun bloque pero hay tests fallidos conocidos, deja al
        # menos una entrada por test para no perder la senal.
        if not failures and parsed.failed_tests:
            error_type, message = _error_type_and_message(combined)
            probable_file, probable_line = _pick_probable_frame(combined)
            for test_id in parsed.failed_tests:
                failures.append(
                    FailureDiagnosis(
                        test_id=test_id,
                        probable_file=probable_file,
                        probable_line=probable_line,
                        error_type=error_type,
                        message=message,
                        root_cause_hypothesis=_root_cause_for(error_type, probable_file, probable_line),
                    )
                )

    return TestFailureReport(
        command=command or parsed.command,
        returncode=returncode,
        outcome=outcome,
        passed=parsed.passed,
        failed=parsed.failed,
        errors=parsed.errors,
        failures=tuple(failures),
        raw_excerpt=combined[-2000:],
        parse_ok=parsed.parse_ok,
    )
