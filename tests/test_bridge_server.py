"""BridgeStdioServer: framing NDJSON de stdin y blindaje del canal stdout.

Verifica que un ``print()`` del engine cae en stderr (por el redirect que aplica
run_stdio_bridge) y jamas corrompe el stdout NDJSON, replicando el patron de
``chatbot/mcp_server.py``.
"""

from __future__ import annotations

import io
import json
import threading
from contextlib import redirect_stdout

from nexo.bridge.server import BridgeStdioServer

_NOISE = "RUIDO_QUE_NO_DEBE_ENTRAR_AL_CANAL"


class PrintingEngine:
    """Engine falso que imprime a stdout durante process (debe ir a stderr)."""

    def __init__(self) -> None:
        self.pending_patch = None
        self.pending_action = None
        self.pending_plan = None

    def process(self, user_input, progress_callback=None, stream_callback=None):
        print(_NOISE)  # va a sys.stdout -> redirigido a stderr por run_stdio_bridge
        if stream_callback is not None:
            stream_callback("hi")
        return "listo"


def _run(lines: list[str], engine, *, finish_chat: bool = False) -> tuple[str, str]:
    turn_ended = threading.Event()

    class Input(io.StringIO):
        # El stub de IOBase usa bytes; StringIO lee texto.
        def readline(self, size: int | None = -1) -> str:  # type: ignore[override]
            line = super().readline(-1 if size is None else size)
            if finish_chat and line.strip() and json.loads(line).get("type") == "shutdown":
                assert turn_ended.wait(5), "El bridge no termino el turno antes de shutdown"
            return line

    class Output(io.StringIO):
        def write(self, line: str) -> int:
            written = super().write(line)
            if json.loads(line)["type"] == "turn.end":
                turn_ended.set()
            return written

    stdin = Input("".join(lines))
    stdout = Output()
    stderr = io.StringIO()
    server = BridgeStdioServer(engine, stdin=stdin, stdout=stdout)
    # Igual que run_stdio_bridge: el protocolo va al stdout capturado; cualquier
    # print() cae en stderr por el redirect activo durante el serve.
    with redirect_stdout(stderr):
        server.serve_forever()
    return stdout.getvalue(), stderr.getvalue()


def test_serve_frames_ndjson_and_isolates_stdout():
    lines = [
        json.dumps({"type": "hello", "id": 1}) + "\n",
        json.dumps({"type": "chat", "id": 2, "conversation_id": "desktop-default", "text": "hola"}) + "\n",
        json.dumps({"type": "shutdown", "id": 3}) + "\n",
    ]
    out, err = _run(lines, PrintingEngine(), finish_chat=True)

    emitted = [json.loads(line) for line in out.splitlines() if line.strip()]
    types = [event["type"] for event in emitted]
    assert "ready" in types
    assert "message" in types
    assert "turn.end" in types
    # el print del engine NO entro al canal NDJSON; fue a stderr.
    assert _NOISE not in out
    assert _NOISE in err
    # y el mensaje autoritativo se preservo.
    message = next(event for event in emitted if event["type"] == "message")
    assert message["text"] == "listo"


def test_blank_lines_are_ignored():
    lines = ["\n", "   \n", json.dumps({"type": "shutdown"}) + "\n"]
    out, _ = _run(lines, PrintingEngine())
    emitted = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert [event["type"] for event in emitted] == ["ack"]  # solo el ack del shutdown


def test_invalid_json_line_emits_error_without_crashing():
    lines = ["{no es json}\n", json.dumps({"type": "shutdown"}) + "\n"]
    out, _ = _run(lines, PrintingEngine())
    emitted = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert any(event["type"] == "error" for event in emitted)
    assert any(event["type"] == "ack" for event in emitted)  # siguio vivo tras el error
