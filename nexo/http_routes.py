from __future__ import annotations

from nexo.http_routes_context import dispatch_context_get, dispatch_context_post
from nexo.http_routes_control import dispatch_control_post
from nexo.http_routes_conversation import dispatch_conversation_get, dispatch_conversation_post
from nexo.http_routes_runtime import dispatch_runtime_get, dispatch_runtime_post
from nexo.http_routes_status import dispatch_status_get


def dispatch_get(handler, parsed) -> None:
    if dispatch_status_get(handler, parsed):
        return
    if dispatch_context_get(handler, parsed):
        return
    if dispatch_conversation_get(handler, parsed):
        return
    if dispatch_runtime_get(handler, parsed):
        return
    handler._json(404, {"error": "not found"})


def dispatch_post(handler, parsed) -> None:
    if dispatch_control_post(handler, parsed):
        return
    if dispatch_context_post(handler, parsed):
        return
    if dispatch_conversation_post(handler, parsed):
        return
    if dispatch_runtime_post(handler, parsed):
        return
    handler._json(404, {"error": "not found"})
