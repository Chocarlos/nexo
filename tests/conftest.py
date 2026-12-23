from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.licensing import LICENSE_ENFORCEMENT_ENV, LICENSE_FILE_ENV

# NX-13: en hosts sin DPAPI/keyring (p. ej. Ubuntu CI) el backend activo de
# credenciales es el archivo base64, que ahora exige opt-in explicito para
# ESCRIBIR. La suite ejercita semantica de almacenamiento, no el gate;
# tests/test_credentials_optin.py cubre el fail-closed quitando la variable.
os.environ.setdefault("NEXO_ALLOW_FILE_CREDENTIALS", "1")


@pytest.fixture(autouse=True)
def _isolate_license_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Aisla licencia y contador de uso (usage.json) del perfil real.

    Sin esto, cualquier test que alcance default_license_path() o
    default_license_usage_store() sin inyeccion explicita (p. ej. un
    ReportGenerator sin usage_store) escribe en %LOCALAPPDATA%/Nexo o
    ~/.config/nexo REALES del usuario. Los tests que necesitan su propia
    ruta siguen pudiendo fijar NEXO_LICENSE_FILE por encima (setenv o
    patch.dict posteriores ganan); esta fixture solo cambia el default
    del proceso durante cada test.

    Acoplamiento a vigilar: el aislamiento de usage.json es TRANSITIVO
    (LicenseUsageStore deriva su ruta de default_license_path().with_name).
    Si algun dia usage.json gana su propia env var, hay que fijarla tambien
    aqui; hoy basta con NEXO_LICENSE_FILE.
    """
    license_dir = tmp_path / "license-isolated"
    license_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv(LICENSE_FILE_ENV, str(license_dir / "license.json"))


@pytest.fixture(autouse=True)
def _pin_license_enforcement_advisory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hace la suite independiente de la llave publica oficial empaquetada (C6).

    Con prod-2026-10-26 en nexo/license_public_keys.json el default de produccion es
    `enforced` (license_enforcement_enabled) y la edicion Free deniega cloud_profiles y
    limita repos, misiones y jobs. La suite modela la edicion Free informativa; los tests
    que ejercitan enforcement lo piden con NEXO_LICENSE_ENFORCEMENT=1 o parcheando las llaves
    empaquetadas (tests/test_licensing.py, test_free_journey_enforced.py) y el default con
    llave lo cubren test_licensing y test_packaging. Un test puede fijar o quitar la variable
    por encima de esta fixture (setenv/delenv/patch.dict posteriores ganan).
    """
    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "0")


@pytest.fixture(autouse=True)
def _no_background_isolation_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """El sidecar sondea el tier de aislamiento en un hilo al crear cada motor (`_build_engine`).

    La suite no debe lanzar `wsl.exe` en segundo plano ni dejar hilos que sostengan DETECTION_LOCK
    mientras otra prueba parchea la deteccion; tests/test_shell_runner_lazy_isolation.py lo activa
    explicitamente donde lo ejercita.
    """
    monkeypatch.setenv("NEXO_BRIDGE_WARM_ISOLATION", "0")


@pytest.fixture
def temp_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / ".git").mkdir()
    (workspace / "example.py").write_text("print('hola')\n", encoding="utf-8")
    return workspace


@pytest.fixture
def mock_ollama_client() -> MagicMock:
    client = MagicMock()
    client.chat.return_value = "respuesta mock"
    return client


@pytest.fixture
def mock_engine(temp_workspace: Path) -> ChatbotEngine:
    return ChatbotEngine._create_for_project(
        Settings(workspace_path=temp_workspace),
        temp_workspace,
    )
