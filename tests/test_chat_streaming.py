from __future__ import annotations

import json
import threading

import pytest

from nexo.cancellation import OperationCancelled, cancellation_scope
from nexo.chat_streaming import StreamProtocolError, collect_ollama_stream, collect_openai_stream, iter_stream_lines


def _sse(*payloads):
    for payload in payloads:
        yield f"data: {json.dumps(payload, ensure_ascii=False)}".encode()
        yield b""


def _delta(**delta):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}


def test_sse_emits_utf8_text_before_completion_and_preserves_usage():
    seen = []

    def lines():
        yield b": keepalive"
        yield from _sse(_delta(content="Hola á"))
        assert seen == ["Hola á"]
        yield from _sse(_delta(reasoning_content="private", content="!"))
        yield from _sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        yield from _sse({"choices": [], "usage": {"prompt_tokens": 17, "completion_tokens": 3}})
        yield b"data: [DONE]"
        yield b""

    wire = collect_openai_stream(lines(), seen.append)
    assert seen == ["Hola á", "!"]
    assert wire["choices"][0]["message"]["content"] == "Hola á!"
    assert wire["usage"]["prompt_tokens"] == 17
    assert wire["choices"][0]["finish_reason"] == "stop"


def test_sse_assembles_interleaved_tool_deltas_by_index():
    wire = collect_openai_stream(
        [
            *_sse(
                _delta(
                    tool_calls=[
                        {"index": 1, "id": "b", "function": {"name": "second", "arguments": '{"n":'}},
                        {"index": 0, "id": "a", "function": {"name": "first", "arguments": '{"n":'}},
                    ]
                )
            ),
            *_sse(
                _delta(
                    tool_calls=[
                        {"index": 0, "function": {"arguments": "1}"}},
                        {"index": 1, "function": {"arguments": "2}"}},
                    ]
                )
            ),
            *_sse({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
            b"data: [DONE]",
            b"",
        ],
        lambda _text: pytest.fail("tool arguments must not become visible text"),
    )
    calls = wire["choices"][0]["message"]["tool_calls"]
    assert [(c["id"], c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls] == [
        ("a", "first", {"n": 1}),
        ("b", "second", {"n": 2}),
    ]


@pytest.mark.parametrize(
    "lines",
    [
        list(_sse(_delta(content="partial"))),
        [b"data: {broken", b""],
        list(_sse({"error": {"message": "secret-key"}})),
        list(_sse(["unexpected"])),
        [b"data: [DONE]", b""],
    ],
)
def test_sse_rejects_truncated_invalid_error_and_empty_streams(lines):
    with pytest.raises(StreamProtocolError) as exc:
        collect_openai_stream(lines, lambda _text: None)
    assert "secret-key" not in str(exc.value)


def test_sse_multiline_event_and_other_choices_are_not_mixed():
    wire = collect_openai_stream(
        [
            b'data: {"choices": [',
            b'data: {"index": 1, "delta": {"content": "wrong"}},',
            b'data: {"index": 0, "delta": {"content": "right"}, "finish_reason": "stop"}]}',
            b"",
            b"data: [DONE]",
            b"",
        ],
        lambda _text: None,
    )
    assert wire["choices"][0]["message"]["content"] == "right"


def test_sse_rejects_incomplete_tool_arguments_even_with_done():
    with pytest.raises(StreamProtocolError):
        collect_openai_stream(
            [
                *_sse(_delta(tool_calls=[{"index": 0, "function": {"name": "read", "arguments": "{"}}])),
                b"data: [DONE]",
                b"",
            ],
            lambda _text: None,
        )


def test_named_sse_error_after_finish_is_not_success():
    with pytest.raises(StreamProtocolError):
        collect_openai_stream(
            [
                *_sse({"choices": [{"delta": {"content": "text"}, "finish_reason": "stop"}]}),
                b"event: error",
                b'data: {"message": "secret"}',
                b"",
            ],
            lambda _text: None,
        )


@pytest.mark.parametrize("index", [-1, 16, True, "0"])
def test_sse_rejects_untrusted_tool_indices(index):
    with pytest.raises(StreamProtocolError):
        collect_openai_stream(
            [
                *_sse(_delta(tool_calls=[{"index": index, "function": {"name": "x", "arguments": "{}"}}])),
                b"data: [DONE]",
                b"",
            ],
            lambda _text: None,
        )


def test_sse_bounds_tool_arguments_and_whole_stream(monkeypatch):
    monkeypatch.setattr("nexo.chat_streaming.MAX_TOOL_ARGUMENTS", 5)
    with pytest.raises(StreamProtocolError):
        collect_openai_stream(
            [
                *_sse(_delta(tool_calls=[{"index": 0, "function": {"name": "x", "arguments": '{"abc":1}'}}])),
                b"data: [DONE]",
                b"",
            ],
            lambda _text: None,
        )
    monkeypatch.setattr("nexo.chat_streaming.MAX_STREAM_CHARS", 20)
    with pytest.raises(StreamProtocolError):
        collect_openai_stream(_sse(_delta(content="x" * 21)), lambda _text: None)


def test_ollama_accumulates_tools_and_terminal_telemetry():
    seen = []
    wire = collect_ollama_stream(
        [
            json.dumps({"message": {"thinking": "private", "content": "Voy "}}),
            json.dumps(
                {
                    "message": {
                        "content": "a leer",
                        "tool_calls": [
                            {"function": {"name": "read_file", "arguments": {"path": "á.py"}}},
                        ],
                    }
                }
            ),
            json.dumps({"done": True, "done_reason": "stop", "prompt_eval_count": 11, "eval_count": 4}),
        ],
        seen.append,
    )
    assert seen == ["Voy ", "a leer"]
    assert wire["message"]["content"] == "Voy a leer"
    assert wire["message"]["tool_calls"][0]["function"]["arguments"] == {"path": "á.py"}
    assert wire["prompt_eval_count"] == 11


@pytest.mark.parametrize(
    "lines",
    [
        [json.dumps({"message": {"content": "partial"}})],
        [json.dumps({"error": "secret-key"})],
        ["[]"],
        ["not-json"],
        [json.dumps({"done": True})],
    ],
)
def test_ollama_rejects_incomplete_invalid_and_empty_streams(lines):
    with pytest.raises(StreamProtocolError) as exc:
        collect_ollama_stream(lines, lambda _text: None)
    assert "secret-key" not in str(exc.value)


@pytest.mark.parametrize(
    "collector,lines",
    [
        (collect_openai_stream, list(_sse(_delta(content="first"), _delta(content="second")))),
        (collect_ollama_stream, [json.dumps({"message": {"content": t}}) for t in ["first", "second"]]),
    ],
)
def test_cancellation_after_first_chunk_is_control_flow(collector, lines):
    event = threading.Event()
    seen = []

    def emit(text):
        seen.append(text)
        event.set()

    with cancellation_scope(event), pytest.raises(OperationCancelled):
        collector(lines, emit)
    assert seen == ["first"]


def test_transport_line_budget_is_enforced_before_a_newline(monkeypatch):
    monkeypatch.setattr("nexo.chat_streaming.MAX_LINE_CHARS", 4)
    with pytest.raises(StreamProtocolError, match="linea"):
        list(iter_stream_lines([b"123", b"45"]))


def test_transport_handles_utf8_split_across_network_chunks():
    data = 'data: {"choices":[{"delta":{"content":"á"},"finish_reason":"stop"}]}\n\n'.encode()
    wire = collect_openai_stream(iter_stream_lines(bytes([byte]) for byte in data), lambda _text: None)
    assert wire["choices"][0]["message"]["content"] == "á"


def test_blank_heartbeat_budget_is_finite(monkeypatch):
    monkeypatch.setattr("nexo.chat_streaming.MAX_STREAM_LINES", 3)
    with pytest.raises(StreamProtocolError):
        collect_openai_stream([b""] * 4, lambda _text: None)


@pytest.mark.parametrize(
    "payload",
    [
        {"choices": "invalid"},
        {"choices": [False]},
        {"choices": [{"delta": "invalid"}]},
        {"choices": [{"delta": {"content": ["invalid"]}}]},
        {"choices": [{"finish_reason": 1}]},
        _delta(tool_calls="invalid"),
        _delta(tool_calls=[False]),
        _delta(tool_calls=[{"index": 0, "function": "invalid"}]),
        _delta(tool_calls=[{"index": 0, "type": "custom", "function": {}}]),
        _delta(tool_calls=[{"index": 0, "function": {"name": 4}}]),
        _delta(tool_calls=[{"index": 0, "function": {"arguments": "{}"}}]),
        _delta(tool_calls=[{"index": 0, "function": {"name": "read", "arguments": "[]"}}]),
        _delta(tool_calls=[{"index": 0}] * 17),
    ],
)
def test_malformed_sse_cannot_produce_executable_tools(payload):
    with pytest.raises(StreamProtocolError):
        collect_openai_stream([*_sse(payload), b"data: [DONE]", b""], lambda _text: None)


@pytest.mark.parametrize(
    "message",
    [
        "invalid",
        {"tool_calls": "invalid"},
        {"tool_calls": [False]},
        {"tool_calls": [{"function": {"name": "x" * 129, "arguments": {}}}]},
        {"tool_calls": [{"function": {"name": "x", "arguments": "{}" * 10001}}]},
    ],
)
def test_malformed_ollama_cannot_produce_executable_tools(message):
    with pytest.raises(StreamProtocolError):
        collect_ollama_stream([json.dumps({"message": message, "done": True})], lambda _text: None)


def test_post_finish_text_is_rejected():
    with pytest.raises(StreamProtocolError):
        collect_openai_stream(
            [
                *_sse({"choices": [{"delta": {"content": "first"}, "finish_reason": "stop"}]}),
                *_sse(_delta(content="second")),
                b"data: [DONE]",
                b"",
            ],
            lambda _text: None,
        )


def test_unterminated_final_sse_event_can_complete_but_not_hide_error():
    wire = collect_openai_stream(
        [
            b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}',
        ],
        lambda _text: None,
    )
    assert wire["choices"][0]["message"]["content"] == "ok"
    with pytest.raises(StreamProtocolError):
        collect_openai_stream([b"event: error", b'data: {"message":"secret"}'], lambda _text: None)


def test_invalid_utf8_is_rejected():
    with pytest.raises(StreamProtocolError, match="UTF-8"):
        collect_openai_stream([b"data: \xff"], lambda _text: None)


def test_raw_transport_budget_and_final_pending_line(monkeypatch):
    assert list(iter_stream_lines([b"one\ntw", b"o"])) == [b"one", b"two"]
    monkeypatch.setattr("nexo.chat_streaming.MAX_STREAM_CHARS", 3)
    with pytest.raises(StreamProtocolError):
        list(iter_stream_lines([b"123", b"4"]))
