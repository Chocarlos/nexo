"""Datos sinteticos aislados del runtime para NEXO_TUI_DEMO=1."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from nexo.terminal.bridge_client import TerminalBridgeClient, _Started


class DemoModels:
    def runtime_snapshot(self, *, force: bool = False) -> dict[str, Any]:
        return {
            "active": {"alias": "qwen2.5:7b", "provider": "ollama"},
            "providers": [{"provider": "ollama", "available": True}],
            "selection": {"mode": "auto"},
        }


class DemoMultiplexer:
    active_conversation_id = "demo"

    def __init__(self, emit: Any) -> None:
        self.emit = emit

    def handle(self, request: dict[str, Any]) -> bool:
        kind = request["type"]
        envelope = {"id": request.get("id"), "conversation_id": "demo"}
        if kind == "hello":
            self.emit({"type": "ready", "capabilities": {"features": {"approvals": 1}}})
            self.emit({"type": "parallelism.changed", "parallelism": 2})
            self.emit(
                {
                    "type": "conversation.changed",
                    "conversation_id": "demo",
                    "conversation": {"title": "DEMO · Arreglar login"},
                }
            )
            self.emit({"type": "runtime.status", "conversation_id": "demo", "status": "awaiting_approval"})
        elif kind == "mission.get":
            self.emit(
                {
                    **envelope,
                    "type": "mission.snapshot",
                    "mission": {
                        "goal": "Arreglar login",
                        "status": "awaiting_approval",
                        "phase": "Correccion",
                        "steps_done": 2,
                        "active": True,
                    },
                }
            )
        elif kind == "proc.list":
            self.emit(
                {
                    **envelope,
                    "type": "mission.extras.snapshot",
                    "extras": {
                        "kind": "processes",
                        "available": True,
                        "rows": [{"command": "pytest tests/test_auth.py", "state": "exited", "exit_code": 1}],
                    },
                }
            )
        elif kind == "approval.list":
            self.emit(
                {
                    **envelope,
                    "type": "approval.list.result",
                    "items": [
                        {
                            "id": "demo-patch",
                            "source": "tools",
                            "kind": "patch",
                            "summary": "DEMO · Editar auth.py",
                            "risk": "medium",
                            "session_id": "demo",
                        }
                    ],
                }
            )
        elif kind == "model.list":
            self.emit({"type": "ack", **envelope})
            self.emit(
                {
                    "type": "model.catalog",
                    "conversation_id": "demo",
                    "models": [
                        {
                            "target_id": "auto",
                            "provider": "auto",
                            "model": "auto",
                            "display_name": "Auto",
                            "origin": "configured",
                            "scope": "local",
                            "ready": True,
                            "blocker": None,
                            "capabilities": ["automatic_selection"],
                            "discovery_verified": True,
                        },
                        {
                            "target_id": "ollama/qwen2.5:7b",
                            "provider": "ollama",
                            "model": "qwen2.5:7b",
                            "display_name": "qwen2.5:7b (DEMO)",
                            "origin": "configured",
                            "scope": "local",
                            "ready": True,
                            "blocker": None,
                            "capabilities": ["chat"],
                            "discovery_verified": True,
                        },
                    ],
                }
            )
        elif kind == "model.action" and request.get("operation") == "status":
            self.emit(
                {
                    **envelope,
                    "type": "model.action.result",
                    "result": {
                        "operation": "status",
                        "status": "ok",
                        "summary": "DEMO · perfiles simulados",
                        "details": {
                            "profiles": [
                                {
                                    "alias": "local_default",
                                    "provider": "ollama",
                                    "model": "qwen2.5:7b",
                                    "scope": "local",
                                    "enabled": True,
                                }
                            ],
                            "fallback_order": ["local_default"],
                        },
                        "approval_id": None,
                        "confirmation_token": None,
                        "expires_at": None,
                    },
                }
            )
        elif kind == "credentials.list":
            self.emit({"type": "ack", **envelope})
            self.emit(
                {
                    "type": "credentials.catalog",
                    "conversation_id": "demo",
                    "credentials": [
                        {
                            "name": "OPENAI_API_KEY",
                            "hint": "DEMO · sin credenciales",
                            "storage": "",
                            "source": "missing",
                            "updated_at": "",
                            "profiles": [],
                        }
                    ],
                }
            )
        elif kind == "cloud.policy.get":
            self.emit(
                {
                    **envelope,
                    "type": "cloud.policy.changed",
                    "policy": {
                        "project_id": "demo-project",
                        "available": False,
                        "enabled": False,
                        "consent_version": None,
                        "current_consent_version": "2026-07-17.v1",
                        "accepted_at": None,
                        "updated_at": None,
                        "requires_reconsent": False,
                        "reason": "DEMO · solo local",
                        "configured": False,
                        "inherits_global": True,
                    },
                }
            )
        elif kind == "isolation.get":
            self.emit(
                {
                    **envelope,
                    "type": "isolation.changed",
                    "isolation": {
                        "preferences": {
                            "mode": "untrusted_only",
                            "provider": "auto",
                            "image": "nexo-sandbox:latest",
                            "memory": "2g",
                            "cpus": "2",
                            "pids_limit": 256,
                            "session": "oneshot",
                            "host_on_approval": False,
                        },
                        "status": {
                            "kind": "none",
                            "provider": "none",
                            "available": False,
                            "real": False,
                            "can_execute": False,
                            "wrapper_ready": False,
                            "reason": "DEMO · simulado",
                            "risk_profile": None,
                        },
                        "restart_required": False,
                        "env_locked": [],
                    },
                }
            )
        elif kind == "diagnostics.get":
            self.emit(
                {
                    **envelope,
                    "type": "diagnostics.snapshot",
                    "diagnostics": {
                        "license": {
                            "edition": "free",
                            "status": "demo",
                            "source": "demo",
                            "expires_at": None,
                            "degraded_to_free": False,
                            "enforcement": None,
                        }
                    },
                }
            )
        elif kind == "chat":
            turn = {**envelope, "turn_id": "demo-turn"}
            self.emit({**turn, "type": "turn.start"})
            self.emit(
                {
                    **turn,
                    "type": "message",
                    "text": "DEMO · Ejemplo de respuesta. Los datos de esta sesion son sinteticos.",
                }
            )
            self.emit({**turn, "type": "turn.end", "status": "ok"})
        elif kind == "shutdown":
            return False
        else:
            self.emit({**envelope, "type": "error", "message": "Accion no disponible en demo"})
        return True

    def close(self) -> None:
        pass

    def wait(self, timeout: float = 10) -> None:
        pass


def demo_bridge() -> TerminalBridgeClient:
    def build(emit: Any) -> _Started:
        engine = SimpleNamespace(
            event_bus=None,
            agent_runtime=None,
            settings=None,
            mode="programacion",
            pending_action=None,
            pending_patch=None,
            reasoning_effort_override="medium",
            project_context=SimpleNamespace(
                profile=SimpleNamespace(project_name="mi-proyecto", root_path="demo", data_dir=None)
            ),
            model_caller=DemoModels(),
            model_registry=SimpleNamespace(aliases=lambda: ("qwen2.5:7b",)),
        )
        return _Started(DemoMultiplexer(emit), engine)

    return TerminalBridgeClient(build)
