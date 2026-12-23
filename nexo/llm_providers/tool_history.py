"""Historial Chat Completions/Ollama con parejas nativas assistant/resultado.

Referencias de wire:
https://developers.openai.com/api/docs/guides/function-calling
https://docs.ollama.com/capabilities/tool-calling
"""

from collections.abc import Sequence
from typing import Any

from .base import ModelMessageInput, ToolResultContent, legacy_text_messages, normalize_model_messages


def native_chat_messages(messages: Sequence[ModelMessageInput], *, ollama: bool = False) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    call_names: dict[str, str] = {}
    for message in normalize_model_messages(messages):
        if message.role == "tool" and isinstance(message.content, tuple):
            results = [block for block in message.content if isinstance(block, ToolResultContent)]
            if results:
                for result in results:
                    item: dict[str, Any] = {"role": "tool", "content": result.content}
                    if ollama:
                        # Ollama identifies the result by function name; the
                        # shared DTO retains its opaque call ID for other wires.
                        item["tool_name"] = call_names.get(result.tool_call_id, result.tool_call_id)
                    else:
                        item["tool_call_id"] = result.tool_call_id
                    payload.append(item)
                continue
        item = dict(legacy_text_messages((message,))[0])
        if message.tool_calls:
            item["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": call.parsed_arguments() if ollama else call.arguments or "{}",
                    },
                }
                for call in message.tool_calls
            ]
            call_names.update((call.id, call.name) for call in message.tool_calls)
        payload.append(item)
    return payload
