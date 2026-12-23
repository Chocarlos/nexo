"""Measure fresh CLI processes with private profiles and no model downloads.

Run with the project Python: python scripts/measure_cli_startup.py --out result.json.
This does not flush the operating system filesystem cache or benchmark model inference.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import BinaryIO


def measure(root: Path, label: str, args: list[str], timeout: float) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="nexo-startup-probe-") as temporary:
        profile = Path(temporary)
        env = os.environ.copy()
        for variable in ("PYTHONUTF8", "PYTHONIOENCODING"):
            env.pop(variable, None)
        env.update(
            {
                "PYTHONPATH": str(root),
                "NEXO_DATA_HOME": str(profile / "profile"),
                "NEXO_DATA_DIR": str(profile / "workspace-data"),
                "NEXO_LICENSE_FILE": str(profile / "profile" / "license.json"),
                "NEXO_ALLOW_CLOUD_FALLBACK": "0",
                "NEXO_ASK_BEFORE_CLOUD": "1",
                "NEXO_MODEL_PRIVACY_MODE": "privacy_strict",
                "EMBEDDING_ALLOW_DOWNLOAD": "0",
                "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
            }
        )
        started = time.perf_counter()
        first: dict[str, float] = {}
        streams = {"stdout": bytearray(), "stderr": bytearray()}
        guard = threading.Lock()
        process = subprocess.Popen(
            [sys.executable, *args],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def collect(name: str, stream: BinaryIO) -> None:
            for line in iter(stream.readline, b""):
                with guard:
                    first.setdefault(name, time.perf_counter() - started)
                    streams[name].extend(line)

        assert process.stdout is not None and process.stderr is not None
        readers = [
            threading.Thread(target=collect, args=("stdout", process.stdout), daemon=True),
            threading.Thread(target=collect, args=("stderr", process.stderr), daemon=True),
        ]
        for reader in readers:
            reader.start()
        timed_out = False
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            code = process.wait()
        elapsed = time.perf_counter() - started
        for reader in readers:
            reader.join(timeout=5)
        complete = not any(reader.is_alive() for reader in readers)
        with guard:
            result: dict[str, object] = {
                "label": label,
                "seconds": round(elapsed, 3),
                "exit_code": code,
                "first_output_seconds": round(min(first.values()), 3) if first else None,
                "stdout_bytes": len(streams["stdout"]),
                "stderr_bytes": len(streams["stderr"]),
                "timed_out": timed_out,
                "capture_complete": complete,
            }
            if label.startswith("doctor"):
                try:
                    report = json.loads(streams["stdout"].decode("utf-8"))
                    result["json_valid"] = isinstance(report, dict) and "checks" in report
                except (UnicodeError, ValueError):
                    result["json_valid"] = False
        if complete:
            process.stdout.close()
            process.stderr.close()
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timeout", type=float, default=90)
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout debe ser mayor que cero")
    root = Path(__file__).resolve().parents[1]
    commands = [
        ("import-nexo-cli", ["-c", 'import nexo.cli; print("IMPORTED", flush=True)']),
        ("help", ["-m", "nexo.cli", "--help"]),
        ("version", ["-m", "nexo.cli", "--version"]),
        ("doctor-1", ["-m", "nexo.cli", "doctor", "--json"]),
        ("doctor-2", ["-m", "nexo.cli", "doctor", "--json"]),
    ]
    results = []
    for label, command in commands:
        result = measure(root, label, command, args.timeout)
        results.append(result)
        print(json.dumps(result), flush=True)
    report = {
        "schema": "nexo.cli_startup_measurement.v1",
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "scope": "fresh processes and empty private profiles; OS cache not flushed; no model inference",
        "results": results,
    }
    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return int(
        any(
            result["exit_code"] != 0
            or result["timed_out"]
            or not result["capture_complete"]
            or result.get("json_valid") is False
            for result in results
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
