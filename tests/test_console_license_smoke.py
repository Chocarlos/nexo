"""Smoke local automatizable: licencia visible e importable por HTTP/Console (C5).

Flujo completo contra el servidor HTTP local real con un par de llaves
EFIMERO de prueba (nunca el oficial): la Console sirve el panel de licencia,
un usuario Free enforced importa una licencia professional firmada, el estado
y los gates cambian de verdad, y retirar con token vuelve a Free. Este test
no depende de la capa comercial interna: firma directamente con
``cryptography`` y es seguro para el repo publico. Los pasos manuales
equivalentes para Carlos viven en el runbook comercial interno.
"""

from __future__ import annotations

import base64
import importlib
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from nexo.core import ChatbotEngine
from tests.http_test_utils import start_loopback_server

KEY_ID = "smoke-efimero-c5"
CLEAR_TOKEN = "CONFIRM-CLEAR-LICENSE"


def _ephemeral_keypair() -> tuple[bytes, bytes]:
    """(private_raw, public_raw) de prueba; se descarta al salir del test."""
    ed25519 = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
    serialization = importlib.import_module("cryptography.hazmat.primitives.serialization")
    private_key = ed25519.Ed25519PrivateKey.generate()
    private_raw = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return private_raw, public_raw


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _issue_professional_license(private_raw: bytes) -> str:
    """Firma una licencia professional con el mismo contrato del artefacto."""
    ed25519 = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
    private_key = ed25519.Ed25519PrivateKey.from_private_bytes(private_raw)
    payload = {
        "license_id": "lic_smoke_c5_001",
        "customer_id": "cus_smoke_c5_001",
        "edition": "professional",
        "license_type": "license",
        "status": "active",
        "issued_at": "2026-10-26T00:00:00Z",
        "expires_at": "2099-01-01T00:00:00Z",
        "offline_grace_days": 0,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = private_key.sign(canonical)
    document = {
        "schema": "nexo.license",
        "version": "1.0",
        "algorithm": "ed25519",
        "key_id": KEY_ID,
        "payload": payload,
        "signature": _b64url(signature),
    }
    return json.dumps(document, ensure_ascii=False)


class TestConsoleLicenseSmoke(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self._private_raw, public_raw = _ephemeral_keypair()
        self.env_patcher = patch.dict(
            os.environ,
            {
                "NEXO_LICENSE_ENFORCEMENT": "1",
                "NEXO_LICENSE_FILE": str(self.root / "license.json"),
                "NEXO_LICENSE_PUBLIC_KEYS": json.dumps({KEY_ID: _b64url(public_raw)}),
            },
        )
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)

        from nexo.agent_runtime import AgentRuntime
        from nexo.models import ModelProfile, ModelRegistry

        self.runtime = AgentRuntime.for_project(project_root=self.root, data_dir=self.root / ".nexo")
        self.engine = ChatbotEngine.create_for_conversation(
            conversation_id="console-license-smoke",
            data_root=self.root / "data",
        )
        self.engine.model_registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="local"),
            local_fast=ModelProfile(provider="ollama", model="local"),
            cloud_fallback=ModelProfile(
                provider="openai_compatible_cloud",
                model="cloud",
                base_url="https://api.example.com/v1",
                api_key_env="NEXO_TEST_CLOUD_KEY",
            ),
        )
        self.auth_token = "test-token"
        self.server, self.port = start_loopback_server(self.runtime, engine=self.engine, auth_token=self.auth_token)
        self.addCleanup(self._shutdown)

    def _shutdown(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        close = getattr(self.engine, "close", None)
        if callable(close):
            close()

    def _request(
        self, path: str, *, method: str = "GET", payload: dict | None = None, auth: bool = True
    ) -> tuple[int, str | bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if auth:
            req.add_header("Authorization", f"Bearer {self.auth_token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_console_shows_license_and_import_clear_roundtrip(self) -> None:
        # 1) La Console sirve el panel de licencia desde loopback sin token.
        status, body = self._request("/console", auth=False)
        self.assertEqual(status, 200)
        self.assertIn("Nexo Console", body.decode("utf-8"))
        self.assertIn("licenseInput", body.decode("utf-8"))

        # 2) Estado inicial: Free con enforcement activo.
        status, body = self._request("/license/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["edition"], "free")

        # 3) Importar licencia professional firmada con llave efimera de prueba.
        license_text = _issue_professional_license(self._private_raw)
        status, body = self._request("/license/import", method="POST", payload={"license": license_text})
        self.assertEqual(status, 200, body)
        imported = json.loads(body.decode("utf-8"))
        self.assertEqual(imported["edition"], "professional")
        self.assertEqual(imported["verification"]["signature"], "valid")

        # 4) El estado persiste y habilita el gate cloud_profiles de verdad.
        status, body = self._request("/license/status")
        self.assertEqual(status, 200)
        current = json.loads(body.decode("utf-8"))
        self.assertEqual(current["effective_edition"], "professional")
        self.assertTrue(current["entitlements"]["features"]["cloud_profiles"])
        status, body = self._request("/models/switch", method="POST", payload={"alias": "cloud_fallback"})
        self.assertEqual(status, 200)
        switch = json.loads(body.decode("utf-8"))
        self.assertNotIn("cloud_profiles", switch.get("reason", ""))

        # 5) Retirar exige token de confirmacion.
        status, body = self._request(
            "/license/clear", method="POST", payload={"confirmation_token": "token-equivocado"}
        )
        self.assertEqual(status, 400)

        status, body = self._request("/license/clear", method="POST", payload={"confirmation_token": CLEAR_TOKEN})
        self.assertEqual(status, 200, body)
        cleared = json.loads(body.decode("utf-8"))
        self.assertTrue(cleared["cleared"])
        self.assertEqual(cleared["license"]["edition"], "free")

        # 6) Volver a Free reactiva el gate cloud_profiles.
        status, body = self._request("/models/switch", method="POST", payload={"alias": "cloud_fallback"})
        self.assertEqual(status, 200)
        switch = json.loads(body.decode("utf-8"))
        self.assertFalse(switch["switched"])
        self.assertIn("cloud_profiles", switch["reason"])


if __name__ == "__main__":
    unittest.main()
