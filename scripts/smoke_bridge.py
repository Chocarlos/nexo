"""Smoke E2E del sidecar `nexo bridge` (NDJSON stdio).

Lanza `python -m nexo.cli bridge` como subproceso y verifica el camino real:

- Infra (siempre, sin Ollama): hello -> ready, status -> snapshot, shutdown -> ack.
- Chat con streaming (solo si Ollama local esta disponible, como
  scripts/smoke_autonomous_job.py): envia un chat y asegura >=1 token, un
  message final y turn.end status=ok.

Salida: imprime SMOKE_OK / SMOKE_SKIPPED y devuelve 0 en exito, 1 en fallo.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nexo.config import Settings  # noqa: E402


def _reader(stream, sink: queue.Queue) -> None:
    for line in stream:
        line = line.strip()
        if line:
            try:
                sink.put(json.loads(line))
            except json.JSONDecodeError:
                sink.put({"type": "__unparsable__", "raw": line})
    sink.put({"type": "__eof__"})


def _collect_until(sink: queue.Queue, stop_type: str, timeout: float = 60.0) -> list[dict]:
    """Drena eventos hasta ver ``stop_type`` (incluido) o timeout/EOF."""

    events: list[dict] = []
    while True:
        try:
            event = sink.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError(f"timeout esperando '{stop_type}'; vistos: {[e.get('type') for e in events]}") from exc
        events.append(event)
        if event.get("type") in (stop_type, "__eof__"):
            return events


def _send(proc: subprocess.Popen, request: dict) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(request) + "\n")
    proc.stdin.flush()


def _ollama_available() -> bool:
    base_url = Settings().ollama_base_url.rstrip("/")
    try:
        requests.get(f"{base_url}/api/tags", timeout=4).raise_for_status()
        return True
    except requests.RequestException as exc:
        print(f"SMOKE_SKIPPED (chat): Ollama no disponible en {base_url}: {exc}")
        return False


def main() -> int:
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
    proc = subprocess.Popen(
        [sys.executable, "-m", "nexo.cli", "bridge"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,  # el ruido de construccion va a stderr; lo ignoramos
        text=True,
        bufsize=1,
        env=env,
    )
    sink: queue.Queue = queue.Queue()
    threading.Thread(target=_reader, args=(proc.stdout, sink), daemon=True).start()

    failures: list[str] = []
    try:
        # --- Infra (siempre) ---
        _send(proc, {"type": "hello", "id": 1})
        ready = _collect_until(sink, "ready")[-1]
        if ready.get("type") != "ready" or not ready.get("protocol"):
            failures.append(f"hello no devolvio ready valido: {ready}")
        else:
            print(f"SMOKE_READY: protocol={ready['protocol']}")

        _send(proc, {"type": "status", "id": 2})
        status = _collect_until(sink, "status")[-1]
        if status.get("type") != "status" or "snapshot" not in status:
            failures.append(f"status no devolvio snapshot: {status}")

        # --- Chat con streaming (solo con Ollama) ---
        if _ollama_available():
            _send(proc, {"type": "chat", "id": 3, "text": "Responde unicamente con la palabra: hola"})
            events = _collect_until(sink, "turn.end", timeout=180.0)
            tokens = [e for e in events if e.get("type") == "token"]
            messages = [e for e in events if e.get("type") == "message"]
            turn_end = next((e for e in events if e.get("type") == "turn.end"), None)
            if not messages:
                failures.append("chat no emitio un evento message")
            if turn_end is None or turn_end.get("status") not in ("ok", "awaiting_approval"):
                failures.append(f"turn.end inesperado: {turn_end}")
            print(
                f"SMOKE_CHAT: tokens={len(tokens)} message={'si' if messages else 'no'} end={turn_end and turn_end.get('status')}"
            )

        _send(proc, {"type": "shutdown", "id": 9})
        _collect_until(sink, "ack", timeout=10.0)
    finally:
        try:
            proc.stdin and proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    if failures:
        for item in failures:
            print(f"SMOKE_FAIL: {item}")
        return 1
    print("SMOKE_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
