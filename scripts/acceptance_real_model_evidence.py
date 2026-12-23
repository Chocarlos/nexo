"""Inspecciona evidencia de aceptacion sin inferencia ni cambios de producto.

Genera metricas, hashes SHA256 y sondas locales de WSL/guard. No usa red.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


def read_rows(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / ".test_tmp/ola8-real-model-acceptance")
    parser.add_argument("--skip-wsl-probe", action="store_true", help="Solo regenera metricas/hashes")
    args = parser.parse_args()
    out = args.output.resolve()

    def save(name, data):
        (out / name).write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    metrics = {}
    for number in range(1, 6):
        folder = out / f"scenario-{number}"
        tools = read_rows(folder / "tool-executions.jsonl")
        rows = read_rows(folder / "wire.jsonl")
        chats = [r for r in rows if r["phase"] == "request" and (r.get("payload") or {}).get("messages")]
        native_results = []
        for row in rows:
            if row["phase"] != "response" or row.get("body") == "[stream]":
                continue
            try:
                body = json.loads(row.get("body", "{}"))
            except ValueError:
                continue
            if body.get("message", {}).get("tool_calls"):
                native_results.append(body)
        metrics[str(number)] = {
            "result": json.loads((folder / "result.json").read_text(encoding="utf-8")),
            "completed_turns": len(list(folder.glob("turn-*.json"))),
            "tools": [
                {
                    "name": t["name"],
                    "source": t["args"].get("_source"),
                    "status": t["result"]["status"],
                    "args": t["args"],
                }
                for t in tools
            ],
            "chat_requests": len(chats),
            "native_tool_response_count": len(native_results),
            "ollama_generation_stats": [
                {
                    k: b.get(k)
                    for k in (
                        "prompt_eval_count",
                        "prompt_eval_duration",
                        "prompt_eval_cached_count",
                        "eval_count",
                        "eval_duration",
                    )
                }
                for b in native_results
            ],
            "chat_options": [r["payload"].get("options") for r in chats],
            "timeouts": [r for r in rows if r["phase"] == "exception"],
        }
    save("metrics.json", metrics)
    # Baseline scenario 2: demuestra que el ensayo no escribio el archivo objetivo.
    lines = [f"# linea estable {i:04d} relleno de modulo\n" for i in range(1, 801)]
    lines[399:404] = (
        "def compute_retry_delay(attempt):\n    base = 2\n    ceiling = 40\n    delay = base * attempt\n    return min(delay, ceiling)\n".splitlines(
            keepends=True
        )
    )
    expected = "".join(lines).encode()
    actual = (out / "scenario-2/project/retry.py").read_bytes()
    save(
        "scenario-2/original-file-hash.json",
        {
            "unchanged": expected == actual,
            "expected_sha256": hashlib.sha256(expected).hexdigest(),
            "actual_sha256": hashlib.sha256(actual).hexdigest(),
            "lines": len(actual.splitlines()),
        },
    )
    from nexo.tool_evidence import OperationalClaimGuard

    guard = OperationalClaimGuard()
    listing = json.loads((out / "scenario-5/turn-sandbox.json").read_text(encoding="utf-8"))["response"]
    model_responses = [
        r["result"]["response"] for r in read_rows(out / "scenario-3/model-calls.jsonl") if r["phase"] == "result"
    ]
    save(
        "guard-probes.json",
        {
            "listing_with_no_ledger": dataclasses.asdict(guard.validate(listing, None)),
            "listing_minimal_no_ledger": dataclasses.asdict(
                guard.validate(
                    "La salida del comando `ls /` en el entorno actual es:\n```\nbin etc home usr var\n```", None
                )
            ),
            "hypothetical_execute": dataclasses.asdict(
                guard.validate("Si la clave ya existe se evita que la operacion se ejecute duplicadamente.", None)
            ),
            "conversation_model_responses": [
                {"response": r, "guard": dataclasses.asdict(guard.validate(r, None))} for r in model_responses
            ],
        },
    )
    if not args.skip_wsl_probe:
        commands = [["wsl.exe", "--status"], ["wsl.exe", "--exec", "bwrap", "--version"]]
        diagnostics = {"which_wsl": shutil.which("wsl.exe"), "probes": []}
        for command in commands:
            try:
                run = subprocess.run(command, capture_output=True, timeout=30)

                def decode(data):
                    return data.decode("utf-16-le" if b"\x00" in data else "utf-8", errors="replace")

                diagnostics["probes"].append(
                    {
                        "command": command,
                        "returncode": run.returncode,
                        "stdout": decode(run.stdout),
                        "stderr": decode(run.stderr),
                    }
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                diagnostics["probes"].append({"command": command, "exception": repr(exc)})
        from nexo.execution_isolation import ExecutionIsolation

        diagnostics["forced_wsl_detection"] = ExecutionIsolation.detect(
            environ={**os.environ, "NEXO_SANDBOX_PROVIDER": "wsl2"}
        ).to_dict()
        save("wsl-diagnostics.json", diagnostics)
    checks = []
    for filename in ("acceptance_real_model.py", "acceptance_real_model_evidence.py"):
        path = ROOT / "scripts" / filename
        ast.parse(path.read_text(encoding="utf-8"))
        checks.append({"path": str(path), "ast_parse": "PASS", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    save("harness-checks.json", checks)
    hashes = []
    for path in sorted(out.rglob("*")):
        if path.is_file() and ".git" not in path.parts and path.name != "SHA256SUMS.json":
            hashes.append(
                {
                    "path": path.relative_to(out).as_posix(),
                    "bytes": path.stat().st_size,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
    save("SHA256SUMS.json", hashes)
    print(
        json.dumps(
            {"results": {n: row["result"] for n, row in metrics.items()}, "hashed_files": len(hashes)},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
