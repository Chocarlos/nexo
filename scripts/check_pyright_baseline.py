from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = ROOT / "scripts" / "pyright_global_baseline.json"
DEFAULT_OUTPUT = ROOT / ".test_tmp" / "pyright-global.json"

# Modulos top-level de dependencias OPCIONALES (extras de pyproject). Su
# resolucion depende de que extra este instalado en el entorno de analisis, asi
# que un `reportMissingImports` sobre ellos es ruido ambiental, no deuda de tipos:
# aparece con/sin `[semantic]`, `[keyring]`, `[license]`, `[tui]` instalados. Se
# ignora en AMBOS lados (actual y baseline) para que el gate sea determinista en
# local, WSL y CI sin importar que extras haya. NO filtra otros rules en esos
# ficheros, asi que los errores de tipo reales siguen contando.
OPTIONAL_IMPORT_MODULES = frozenset(
    {
        "sentence_transformers",
        "keyring",
        "cryptography",
        "textual",
    }
)


def _is_optional_import_noise(key: DiagnosticKey) -> bool:
    if key.rule != "reportMissingImports":
        return False
    return any(f'"{module}"' in key.message for module in OPTIONAL_IMPORT_MODULES)


def _without_optional_import_noise(counter: Counter[DiagnosticKey]) -> Counter[DiagnosticKey]:
    return Counter({key: count for key, count in counter.items() if not _is_optional_import_noise(key)})


@dataclass(frozen=True)
class DiagnosticKey:
    file: str
    rule: str
    message: str

    def label(self) -> str:
        return f"{self.file} | {self.rule or 'unknown'} | {self.message}"


def _relative_file(uri: str) -> str:
    raw = uri[8:] if uri.startswith("file:///") else uri
    path = Path(raw)
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def diagnostics_from_report(report: dict[str, object]) -> Counter[DiagnosticKey]:
    raw_diagnostics = report.get("generalDiagnostics", [])
    if not isinstance(raw_diagnostics, list):
        raise ValueError("pyright report no contiene generalDiagnostics como lista")
    diagnostics: Counter[DiagnosticKey] = Counter()
    for item in raw_diagnostics:
        if not isinstance(item, dict):
            raise ValueError("pyright generalDiagnostics contiene elementos invalidos")
        message = str(item.get("message", "")).splitlines()[0]
        diagnostics[
            DiagnosticKey(
                file=_relative_file(str(item.get("file", ""))),
                rule=str(item.get("rule", "")),
                message=message,
            )
        ] += 1
    return _without_optional_import_noise(diagnostics)


def load_baseline(path: Path) -> Counter[DiagnosticKey]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    diagnostics = payload.get("diagnostics", [])
    if not isinstance(diagnostics, list):
        raise ValueError("baseline Pyright invalido: diagnostics debe ser lista")
    counter: Counter[DiagnosticKey] = Counter()
    for item in diagnostics:
        if not isinstance(item, dict):
            raise ValueError("baseline Pyright invalido: entrada no es objeto")
        counter[
            DiagnosticKey(
                file=str(item.get("file", "")),
                rule=str(item.get("rule", "")),
                message=str(item.get("message", "")),
            )
        ] += 1
    return _without_optional_import_noise(counter)


def run_pyright(output_path: Path) -> dict[str, object]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        # --pythonpath fija el entorno de analisis al interprete que corre el gate
        # (sys.executable). Asi pyright resuelve las dependencias instaladas en ESE
        # venv sin importar su ubicacion (.venv, ~/nexo-venv en WSL, runner de CI);
        # evita falsos "Import X could not be resolved" por autodeteccion de python.
        [sys.executable, "-m", "pyright", "nexo", "--outputjson", "--pythonpath", sys.executable],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    output_path.write_text(completed.stdout, encoding="utf-8")
    if not completed.stdout.strip():
        raise RuntimeError("pyright no produjo stdout JSON")
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("pyright produjo JSON invalido") from exc
    if not isinstance(report, dict):
        raise RuntimeError("pyright produjo una raiz JSON invalida")
    return report


def load_report(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("pyright report debe ser objeto JSON")
    return payload


def compare_diagnostics(
    *,
    baseline: Counter[DiagnosticKey],
    actual: Counter[DiagnosticKey],
) -> tuple[Counter[DiagnosticKey], Counter[DiagnosticKey]]:
    return actual - baseline, baseline - actual


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate Pyright global con baseline de deuda legacy.")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--from-report", type=Path, help="usa un JSON ya generado en vez de ejecutar Pyright")
    args = parser.parse_args(argv)

    try:
        baseline = load_baseline(args.baseline)
        report = load_report(args.from_report) if args.from_report else run_pyright(args.output)
        actual = diagnostics_from_report(report)
        new_diagnostics, resolved_diagnostics = compare_diagnostics(baseline=baseline, actual=actual)
    except Exception as exc:
        print(f"[FAIL] pyright global baseline: {exc}")
        return 2

    if new_diagnostics:
        print(
            f"[FAIL] pyright global baseline: {sum(new_diagnostics.values())} diagnosticos nuevos "
            f"(baseline conocido: {sum(baseline.values())})"
        )
        for key, count in new_diagnostics.most_common(25):
            suffix = f" x{count}" if count > 1 else ""
            print(f"  + {key.label()}{suffix}")
        return 1

    resolved = sum(resolved_diagnostics.values())
    note = f"; {resolved} diagnosticos legacy ya no aparecen, actualizar baseline" if resolved else ""
    print(f"[PASS] pyright global baseline: {sum(actual.values())} diagnosticos legacy conocidos{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
