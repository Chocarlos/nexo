"""Bounded wire collectors. Only visible text is emitted; tools wait for completion."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from nexo.cancellation import raise_if_cancelled

MAX_STREAM_CHARS = 8_000_000
MAX_LINE_CHARS = 1_000_000
MAX_STREAM_LINES = 200_000
MAX_TOOL_ARGUMENTS = 20_000
MAX_TOOL_CALLS = 16


class StreamProtocolError(ValueError):
    """Malformed, excessive or incomplete provider output; never includes raw wire."""


def iter_stream_lines(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Bound the pending line before a hostile peer ever sends its newline."""
    pending = bytearray()
    total = 0
    for chunk in chunks:
        raise_if_cancelled()
        total += len(chunk)
        if total > MAX_STREAM_CHARS:
            raise StreamProtocolError("El stream excedio el presupuesto de transporte.")
        for byte in chunk:
            if byte == 10:
                yield bytes(pending)
                pending.clear()
            else:
                if len(pending) >= MAX_LINE_CHARS:
                    raise StreamProtocolError("El stream excedio el presupuesto de linea.")
                pending.append(byte)
    raise_if_cancelled()
    if pending:
        yield bytes(pending)


def _lines(lines: Iterable[str | bytes]) -> Iterator[str]:
    total = 0
    for count, raw in enumerate(lines, start=1):
        raise_if_cancelled()
        try:
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        except UnicodeError as exc:
            raise StreamProtocolError("El stream contiene UTF-8 invalido.") from exc
        total += len(line)
        if count > MAX_STREAM_LINES or len(line) > MAX_LINE_CHARS or total > MAX_STREAM_CHARS:
            raise StreamProtocolError("El stream excedio el presupuesto de transporte.")
        yield line.rstrip("\r")
    raise_if_cancelled()


def _object(data: str, protocol: str) -> dict[str, Any]:
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise StreamProtocolError(f"El provider devolvio {protocol} invalido durante el streaming.") from exc
    if not isinstance(payload, dict):
        raise StreamProtocolError(f"El provider devolvio un objeto {protocol} invalido.")
    if payload.get("error"):
        raise StreamProtocolError("El provider notifico un error durante el streaming.")
    return payload


def _sse_events(lines: Iterable[str | bytes]) -> Iterator[str]:
    data: list[str] = []
    event = ""
    for line in _lines(lines):
        if not line:
            if event == "error":
                raise StreamProtocolError("El provider notifico un error durante el streaming.")
            if data:
                yield "\n".join(data)
                data.clear()
            event = ""
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif line.startswith("event:"):
            event = line[6:].strip()
        # SSE comments, event names, ids and retry directives carry no delta.
    if data:
        if event == "error":
            raise StreamProtocolError("El provider notifico un error durante el streaming.")
        yield "\n".join(data)


def _emit(content: object, pieces: list[str], callback: Callable[[str], None]) -> None:
    if content is None or content == "":
        return
    if not isinstance(content, str):
        raise StreamProtocolError("El stream contiene un delta de texto invalido.")
    pieces.append(content)
    callback(content)
    raise_if_cancelled()


def _append_tool_deltas(raw: object, calls: dict[int, dict[str, Any]]) -> None:
    if raw is None:
        return
    if not isinstance(raw, list) or len(raw) > MAX_TOOL_CALLS:
        raise StreamProtocolError("El stream contiene demasiadas llamadas a herramientas o un formato invalido.")
    for delta in raw:
        if not isinstance(delta, dict):
            raise StreamProtocolError("El stream contiene un delta de herramienta invalido.")
        index = delta.get("index")
        if type(index) is not int or not 0 <= index < MAX_TOOL_CALLS:
            raise StreamProtocolError("El stream contiene un indice de herramienta invalido.")
        call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        function = delta.get("function") or {}
        if not isinstance(function, dict) or delta.get("type", "function") != "function":
            raise StreamProtocolError("El stream contiene una herramienta no soportada.")
        for source, target, key, limit in (
            (delta, call, "id", 128),
            (function, call["function"], "name", 128),
            (function, call["function"], "arguments", MAX_TOOL_ARGUMENTS),
        ):
            fragment = source.get(key)
            if fragment is None:
                fragment = ""
            if not isinstance(fragment, str) or len(target[key]) + len(fragment) > limit:
                raise StreamProtocolError("El stream contiene una herramienta invalida o excede su presupuesto.")
            target[key] += fragment


def _validate_tool(call: dict[str, Any]) -> None:
    function = call.get("function")
    if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"].strip():
        raise StreamProtocolError("El stream termino con una herramienta incompleta.")
    if len(function["name"]) > 128 or len(str(call.get("id", ""))) > 128:
        raise StreamProtocolError("El stream contiene una herramienta que excede su presupuesto.")
    args = function.get("arguments", {})
    encoded = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    if len(encoded) > MAX_TOOL_ARGUMENTS:
        raise StreamProtocolError("El stream excedio el presupuesto de argumentos de herramienta.")
    try:
        parsed = json.loads(encoded)
    except (ValueError, RecursionError) as exc:
        raise StreamProtocolError("El stream termino con argumentos de herramienta incompletos.") from exc
    if not isinstance(parsed, dict):
        raise StreamProtocolError("Los argumentos de herramienta deben ser un objeto JSON.")


def collect_openai_stream(lines: Iterable[str | bytes], callback: Callable[[str], None]) -> dict[str, Any]:
    pieces: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] = {}
    finish_reason = ""
    completed = False
    for data in _sse_events(lines):
        if data == "[DONE]":
            completed = True
            break
        payload = _object(data, "SSE/JSON")
        if isinstance(payload.get("usage"), dict):
            usage = payload["usage"]
        choices = payload.get("choices", [])
        if not isinstance(choices, list):
            raise StreamProtocolError("El stream contiene choices invalidas.")
        for choice in choices:
            if not isinstance(choice, dict):
                raise StreamProtocolError("El stream contiene una choice invalida.")
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or {}
            if not isinstance(delta, dict):
                raise StreamProtocolError("El stream contiene un delta invalido.")
            if finish_reason and (delta.get("content") or delta.get("tool_calls")):
                raise StreamProtocolError("El stream envio contenido despues de finalizar.")
            _emit(delta.get("content"), pieces, callback)
            _append_tool_deltas(delta.get("tool_calls"), calls)
            reason = choice.get("finish_reason")
            if reason is not None:
                if not isinstance(reason, str) or not reason:
                    raise StreamProtocolError("El stream contiene un motivo de finalizacion invalido.")
                finish_reason = reason[:32]
    if not completed and not finish_reason:
        raise StreamProtocolError("El stream se interrumpio antes de finalizar.")
    ordered_calls = [calls[index] for index in sorted(calls)]
    for call in ordered_calls:
        _validate_tool(call)
    content = "".join(pieces)
    if not content.strip() and not ordered_calls:
        raise StreamProtocolError("El provider respondio sin contenido util.")
    return {
        "choices": [{"message": {"content": content, "tool_calls": ordered_calls}, "finish_reason": finish_reason}],
        "usage": usage,
    }


def collect_ollama_stream(lines: Iterable[str | bytes], callback: Callable[[str], None]) -> dict[str, Any]:
    pieces: list[str] = []
    calls: list[dict[str, Any]] = []
    for line in _lines(lines):
        if not line:
            continue
        payload = _object(line, "NDJSON")
        message = payload.get("message") or {}
        if not isinstance(message, dict):
            raise StreamProtocolError("Ollama devolvio un message invalido.")
        _emit(message.get("content"), pieces, callback)
        raw_calls = message.get("tool_calls") or []
        if not isinstance(raw_calls, list) or len(calls) + len(raw_calls) > MAX_TOOL_CALLS:
            raise StreamProtocolError("Ollama excedio el presupuesto de herramientas o devolvio un formato invalido.")
        for call in raw_calls:
            if not isinstance(call, dict):
                raise StreamProtocolError("Ollama devolvio una herramienta invalida.")
            _validate_tool(call)
            calls.append(call)
        if payload.get("done") is True:
            content = "".join(pieces)
            if not content.strip() and not calls:
                raise StreamProtocolError("Ollama respondio sin contenido util.")
            payload["message"] = {"role": "assistant", "content": content, "tool_calls": calls}
            return payload
    raise StreamProtocolError("El stream de Ollama se interrumpio antes de finalizar.")
