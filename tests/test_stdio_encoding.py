from __future__ import annotations

import io

from nexo.stdio_encoding import force_utf8


def test_force_utf8_reconfigures_ansi_text_stream() -> None:
    # Simula el stdout de un pipe en Windows (pagina ANSI cp1252).
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")

    force_utf8(stream)
    stream.write("conexion rechazada: conexión ✓")
    stream.flush()

    assert stream.buffer.getvalue() == "conexion rechazada: conexión ✓".encode()  # UTF-8


def test_force_utf8_tolerates_non_reconfigurable_streams() -> None:
    force_utf8(object())
    force_utf8(None)

    class Closed:
        def reconfigure(self, **_kwargs):
            raise ValueError("closed")

    force_utf8(Closed())


_CHILD = r"""
import subprocess, sys, threading, time
from nexo.stdio_encoding import private_protocol_stdin

stream = private_protocol_stdin(sys.stdin)

def probe():
    start = time.monotonic()
    try:
        subprocess.run([sys.executable, "-c", "print(1)"], capture_output=True, timeout=15, check=True)
        print(f"ok {time.monotonic() - start:.2f}", flush=True)
    except subprocess.TimeoutExpired:
        print("timeout", flush=True)

threading.Thread(target=probe, daemon=True).start()
for line in stream:  # hilo principal bloqueado en el pipe, como BridgeStdioServer
    print(f"line {line.strip()}", flush=True)
"""


def test_children_of_a_process_blocked_reading_its_protocol_pipe_do_not_hang() -> None:
    """Windows: heredar el stdin-pipe de un lector bloqueado colgaba a todo hijo del sidecar."""

    import subprocess
    import sys

    process = subprocess.Popen(
        [sys.executable, "-c", _CHILD],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert process.stdout is not None and process.stdin is not None
        first = process.stdout.readline().strip()
        assert first.startswith("ok "), first
        assert float(first.split()[1]) < 10
        process.stdin.write("sigue vivo\n")
        process.stdin.flush()
        assert process.stdout.readline().strip() == "line sigue vivo"  # el protocolo sigue leyendose
    finally:
        if process.stdin is not None:
            process.stdin.close()
        process.wait(timeout=30)
        if process.stdout is not None:
            process.stdout.close()


def test_private_protocol_stdin_keeps_streams_without_descriptor() -> None:
    import io

    from nexo.stdio_encoding import private_protocol_stdin

    fake = io.StringIO("x\n")
    assert private_protocol_stdin(fake) is fake
