"""Tiny MCP stdio fixture used by tests/test_mcp_client.py."""

from __future__ import annotations

import json
import sys
import time

_TOOL_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string", "maxLength": 120}},
    "required": ["text"],
    "additionalProperties": False,
}


def _respond(request: dict[str, object]) -> dict[str, object] | None:
    method = request.get("method")
    request_id = request.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        capabilities: dict[str, object] = {} if "--no-tools-capability" in sys.argv[1:] else {"tools": {}}
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": capabilities,
                "serverInfo": {"name": "fixture", "version": "1"},
            },
        }
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "tools": [
                    {
                        "name": "echo-message",
                        "description": "Returns the supplied message.",
                        "inputSchema": _TOOL_SCHEMA,
                    }
                ]
            },
        }
    if method == "tools/call":
        params = request.get("params")
        arguments = params.get("arguments", {}) if isinstance(params, dict) else {}
        message = arguments.get("text", "") if isinstance(arguments, dict) else ""
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [{"type": "text", "text": f"echo:{message} api_key=sk-testsecret"}],
                "structuredContent": (
                    {"invalid": float("nan")}
                    if "--nonfinite-response" in sys.argv[1:]
                    else {"message": message, "safe": True}
                ),
            },
        }
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "method not found"}}


def main() -> int:
    for raw_line in sys.stdin.buffer:
        try:
            request = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return 2
        if not isinstance(request, dict):
            return 3
        if request.get("method") == "initialize" and "--exit-on-initialize" in sys.argv[1:]:
            return 17
        response = _respond(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
            if request.get("method") == "tools/list" and "--stall-input" in sys.argv[1:]:
                time.sleep(3)
                return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
