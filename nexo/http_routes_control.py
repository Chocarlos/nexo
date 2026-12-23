from __future__ import annotations

import json

from nexo.http_handlers.git_payloads import mutate_worktree_payload


def dispatch_control_post(handler, parsed) -> bool:
    path = parsed.path
    if path == "/workspace/open":
        try:
            body = handler._read_body()
            handler._json(200, handler._open_workspace(body))
        except (json.JSONDecodeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    elif path == "/models/switch":
        try:
            body = handler._read_body()
            handler._json(200, handler._switch_model(body))
        except (json.JSONDecodeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    elif path == "/models/selection":
        try:
            body = handler._read_body()
            handler._json(200, handler._update_models_selection(body))
        except (json.JSONDecodeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    elif path == "/models/benchmark":
        try:
            handler._discard_body()
            handler._json(200, handler._benchmark_models())
        except ValueError as exc:
            handler._json(400, {"error": str(exc)})
    elif path.startswith("/models/provider/") and path.endswith("/test"):
        parts = [item for item in path.split("/") if item]
        try:
            handler._discard_body()
            handler._json(200, handler._test_model_provider(parts[2]))
        except (IndexError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    elif path == "/security/policy/check":
        try:
            body = handler._read_body()
            handler._json(200, handler._check_security_policy(body))
        except (json.JSONDecodeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    elif path == "/license/import":
        try:
            body = handler._read_body()
            handler._json(200, handler._import_license_payload(body))
        except (json.JSONDecodeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    elif path == "/license/clear":
        try:
            body = handler._read_body()
            handler._json(200, handler._clear_license_payload(body))
        except (json.JSONDecodeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    elif path == "/worktrees":
        try:
            body = handler._read_body()
            status, payload = mutate_worktree_payload(handler, body)
            handler._json(status, payload)
        except (json.JSONDecodeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    elif path.startswith("/tools/") and path.endswith("/run"):
        try:
            body = handler._read_body()
            tool_name = [item for item in path.split("/") if item][1]
            handler._json(200, handler._run_tool(tool_name, body))
        except (json.JSONDecodeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)})
    else:
        return False
    return True
