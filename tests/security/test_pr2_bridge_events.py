from __future__ import annotations

import json

from nexo.bridge.events import tool_result


def test_tool_result_event_redacts_secret_shaped_arguments_and_output() -> None:
    secret = "sk-proj-PR2distinctive_1234567890abcdef"
    event = tool_result(
        "conversation-a",
        "request-a",
        "search",
        {"arguments": {"api_key": secret}, "output": f"result token={secret}"},
    )
    assert secret not in json.dumps(event)


def test_read_file_output_reaches_editor_verbatim() -> None:
    # El editor del Desktop guarda lo que recibe: redactar read_file corromperia
    # el archivo del usuario (p. ej. hashes de integridad de un lockfile).
    content = 'integrity "sha512-Q2h1bmtPZlJhbmRvbUJhc2U2NERhdGFUaGF0TG9va3NIaWdoRW50cm9weQ=="\ntoken=abc123'
    event = tool_result(
        "conversation-a",
        "request-a",
        "read_file",
        {"status": "ok", "output": content, "artifacts": {"path": "package-lock.json"}},
    )
    assert event["result"]["output"] == content


def test_other_tool_outputs_are_still_redacted() -> None:
    secret = "sk-proj-PR2distinctive_1234567890abcdef"
    event = tool_result("conversation-a", "request-a", "search_files", {"status": "ok", "output": f"k={secret}"})
    assert secret not in json.dumps(event)
