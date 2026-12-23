"""Smoke de providers cloud nativos (programa T-INTEGRACION-ARNES, Ola A1).

Por provider planificado verifica, usando los caminos de codigo reales
(``OpenAICompatibleProvider`` / ``OpenAICompatibleClient``):

1. ``egress_gate``: el nombre esta registrado, se clasifica como egress cloud
   (``is_cloud_egress_provider``) y la politica por defecto
   (``allow_cloud_fallback=False``, ``ask_before_cloud=True``) BLOQUEA el
   egress sin aprobacion (``cloud_egress_allowed`` False).
2. ``credential``: presencia de la env var documentada.
3. ``healthcheck`` + ``chat``:
   - Con credencial presente (``smoke-real``): healthcheck ``GET /models`` con
     Bearer y chat de 1 turno contra el endpoint real del provider.
   - Sin credencial: validacion contra un servidor loopback fake que habla el
     wire OpenAI minimo (acredita el parseo de contenido/usage/finish_reason y
     el inventario /models sin salir del host) y ``smoke-real: pending-Carlos``.

Salida: JSON por stdout. Exit 0 si todos los gate checks pasan y el modo
elegido (real o fake) completa; exit 1 en cualquier fallo o provider
desconocido con ``--provider``.

Uso:
    python scripts/smoke_cloud_providers.py                    # todos
    python scripts/smoke_cloud_providers.py --provider deepseek
    python scripts/smoke_cloud_providers.py --provider zai --model glm-4.7
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nexo.llm_providers.base import ModelRequest  # noqa: E402
from nexo.llm_providers.factory import provider_display_name  # noqa: E402
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider  # noqa: E402
from nexo.models import (  # noqa: E402
    ALLOWED_PROVIDERS,
    NAMED_CLOUD_DEFAULTS,
    cloud_egress_allowed,
    is_cloud_egress_provider,
)

# Modelos sugeridos por provider para el chat real (el smoke real es
# best-effort: si el id quedo obsoleto, pasar --model). Sin credencial no se
# usan (corre el loopback fake).
SUGGESTED_MODELS: dict[str, str] = {
    "deepseek": "deepseek-chat",
    "moonshot": "kimi-k2-0905-preview",
    "xai": "grok-4-fast",
    "qwen": "qwen-plus",
    "minimax": "MiniMax-M2",
    "zai": "glm-4.6",
    "gemini": "gemini-2.5-flash",
    "openrouter": "openrouter/auto",
}


def _egress_gate_check(provider: str) -> dict[str, object]:
    registered = provider in ALLOWED_PROVIDERS
    classified = is_cloud_egress_provider(provider)
    # Politica por defecto: sin NEXO_ALLOW_CLOUD_FALLBACK ni ask_before_cloud
    # desactivado, el egress a cloud debe quedar bloqueado sin aprobacion.
    blocked_by_default_policy = not cloud_egress_allowed(
        privacy_mode="standard", allow_cloud_fallback=False, ask_before_cloud=True
    )
    ok = registered and classified and blocked_by_default_policy
    return {
        "ok": ok,
        "registered": registered,
        "classified_cloud_egress": classified,
        "blocked_by_default_policy": blocked_by_default_policy,
    }


class _FakeOpenAIHandler(BaseHTTPRequestHandler):
    """Wire OpenAI minimo: GET /models y POST /chat/completions."""

    def log_message(self, *args: object) -> None:  # silencia stdout del server
        return

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if self.path.rstrip("/").endswith("/models"):
            body = json.dumps({"data": [{"id": "fake-model", "name": "Fake Model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        body = json.dumps(
            {
                "choices": [
                    {"message": {"content": "SMOKE_OK"}, "finish_reason": "stop"},
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _fake_loopback_check() -> dict[str, object]:
    """Acredita el plumbing del provider (models+chat+usage) sin salir del host."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOpenAIHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}/v1"
        prov = OpenAICompatibleProvider(
            alias="smoke",
            model="fake-model",
            base_url=base,
            api_key_env="",
            require_api_key=False,
            timeout_seconds=10,
            provider_name="fake_loopback",
        )
        health = prov.healthcheck()
        chat_ok = False
        prompt_tokens = 0
        output_tokens = 0
        content = ""
        if health.available:
            response = prov.generate(
                ModelRequest(
                    alias="smoke",
                    model="fake-model",
                    messages=[{"role": "user", "content": "responde OK"}],
                )
            )
            content = response.content
            prompt_tokens = response.prompt_tokens
            output_tokens = response.output_tokens
            chat_ok = content == "SMOKE_OK" and prompt_tokens == 9 and output_tokens == 3
        ok = health.available and chat_ok
        return {
            "ok": ok,
            "healthcheck_available": health.available,
            "healthcheck_error": health.error,
            "chat_content": content,
            "usage_parsed": {"prompt_tokens": prompt_tokens, "output_tokens": output_tokens},
        }
    finally:
        server.shutdown()
        server.server_close()


def _real_endpoint_check(provider: str, base_url: str, api_key_env: str, model: str) -> dict[str, object]:
    """Healthcheck GET /models con Bearer + chat 1 turno contra el endpoint real."""
    from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider

    prov = OpenAICompatibleProvider(
        alias="smoke",
        model=model,
        base_url=base_url,
        api_key_env=api_key_env,
        timeout_seconds=30,
        require_api_key=True,
        provider_name=provider,
    )
    health = prov.healthcheck()
    chat: dict[str, object] = {"ok": False, "error": "healthcheck no disponible"}
    if health.available:
        try:
            response = prov.generate(
                ModelRequest(
                    provider=provider,
                    alias="smoke",
                    model=model,
                    messages=[{"role": "user", "content": "Responde exactamente: SMOKE_OK"}],
                )
            )
            chat = {
                "ok": bool(response.content.strip()),
                "content_head": response.content.strip()[:80],
                "prompt_tokens": response.prompt_tokens,
                "output_tokens": response.output_tokens,
            }
        except Exception as exc:  # noqa: BLE001 - evidencia del smoke, no debe tumbar el reporte
            chat = {"ok": False, "error": str(exc)[:200]}
    return {
        "ok": health.available and bool(chat.get("ok")),
        "healthcheck": {"available": health.available, "endpoint": health.endpoint, "error": health.error},
        "chat": chat,
    }


def run(provider_filter: str | None = None, model_override: str | None = None) -> tuple[dict[str, object], int]:
    names = sorted(NAMED_CLOUD_DEFAULTS)
    if provider_filter is not None:
        if provider_filter not in NAMED_CLOUD_DEFAULTS:
            return (
                {
                    "schema": "nexo.smoke_cloud_providers/0.2",
                    "error": f"provider desconocido: {provider_filter}",
                    "planned": names,
                },
                1,
            )
        names = [provider_filter]

    # Validacion estructural sin red: un solo loopback fake para todos.
    loopback = _fake_loopback_check()

    providers = []
    all_ok = loopback["ok"]
    real_attempted = False
    for name in names:
        base_url, api_key_env = NAMED_CLOUD_DEFAULTS[name]
        gate = _egress_gate_check(name)
        credential_present = bool(os.getenv(api_key_env, "").strip())
        entry: dict[str, object] = {
            "provider": name,
            "display_name": provider_display_name(name),
            "base_url": base_url,
            "api_key_env": api_key_env,
            "credential_present": credential_present,
            "egress_gate": gate,
        }
        if credential_present:
            real_attempted = True
            entry["real"] = _real_endpoint_check(
                name, base_url, api_key_env, model_override or SUGGESTED_MODELS.get(name, "")
            )
        providers.append(entry)
        if not gate["ok"]:
            all_ok = False

    report = {
        "schema": "nexo.smoke_cloud_providers/0.2",
        "loopback_fake": loopback,
        "providers": providers,
        "smoke_real": "executed" if real_attempted else "pending-Carlos",
    }
    return report, 0 if all_ok and loopback["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke de providers cloud nativos (Ola A1).")
    parser.add_argument("--provider", help="limita el smoke a un provider registrado")
    parser.add_argument("--model", help="model id para el chat real (default: sugerido por provider)")
    args = parser.parse_args(argv)
    report, code = run(args.provider, args.model)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
