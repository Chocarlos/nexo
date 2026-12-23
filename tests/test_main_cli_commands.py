"""Cobertura en proceso de los subcomandos de la CLI (F2.11, previo a mover main.py al paquete).

Servicios sustituidos por fakes: sin red, sin Ollama y sin tocar el workspace real.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nexo import cli as main


def _exit_code(argv: list[str]) -> int:
    with pytest.raises(SystemExit) as raised:
        main.main(argv)
    return int(raised.value.code or 0)


class _Record:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def to_dict(self, workspace: Path | None = None) -> dict[str, Any]:
        return dict(self._payload)


# ---------------------------------------------------------------- extras


class _FakeExtraManager:
    calls: list[tuple[str, Any]] = []
    installed: list[_Record] = []
    fail_with: Exception | None = None

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        type(self).calls.append(("init", workspace))

    def _maybe_fail(self) -> None:
        if type(self).fail_with is not None:
            raise type(self).fail_with

    def install(self, path: Path, *, expected_sha256: str = "") -> _Record:
        self._maybe_fail()
        type(self).calls.append(("install", (path, expected_sha256)))
        return _Record({"id": "demo", "archive_sha256": "abc"})

    def verify(self, value: str) -> _Record:
        self._maybe_fail()
        return _Record({"id": value, "tree_sha256": "def"})

    def remove(self, value: str) -> None:
        self._maybe_fail()
        type(self).calls.append(("remove", value))

    def rollback(self, value: str) -> None:
        self._maybe_fail()
        type(self).calls.append(("rollback", value))

    def list_installed(self) -> list[_Record]:
        self._maybe_fail()
        return list(type(self).installed)


@pytest.fixture
def extras(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> type[_FakeExtraManager]:
    _FakeExtraManager.calls = []
    _FakeExtraManager.installed = []
    _FakeExtraManager.fail_with = None
    monkeypatch.setattr("nexo.extras.ExtraManager", _FakeExtraManager)
    monkeypatch.setattr(main, "Settings", lambda: SimpleNamespace(workspace_path=tmp_path), raising=False)
    return _FakeExtraManager


def test_extras_list_empty_and_with_entries(
    extras: type[_FakeExtraManager], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main._run_extras_cli([]) == 0
    assert "Ningun extra instalado" in capsys.readouterr().out
    extras.installed = [_Record({"id": "sci", "version": "1.0", "status": "verified", "description": "Cientifico"})]
    assert main._run_extras_cli(["list"]) == 0
    assert "- sci 1.0 [verified] Cientifico" in capsys.readouterr().out
    assert main._run_extras_cli(["list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "nexo.extra_catalog"


def test_extras_actions_text_and_json(
    extras: type[_FakeExtraManager], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    assert main._run_extras_cli(["install", "bundle.zip", "--sha256", "ff", "--workspace", str(workspace)]) == 0
    assert "Extra instalado y verificado: demo (abc)." in capsys.readouterr().out
    assert ("install", (Path("bundle.zip"), "ff")) in extras.calls
    assert ("init", workspace.resolve()) in extras.calls
    assert main._run_extras_cli(["verify", "demo", f"--workspace={workspace}"]) == 0
    assert "Extra verificado: demo (def)." in capsys.readouterr().out
    assert main._run_extras_cli(["remove", "demo"]) == 0
    assert "Extra eliminado: demo." in capsys.readouterr().out
    assert main._run_extras_cli(["rollback", "demo", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"id": "demo", "status": "rolled_back"}


def test_extras_usage_and_errors(extras: type[_FakeExtraManager], capsys: pytest.CaptureFixture[str]) -> None:
    assert main._run_extras_cli(["--bogus"]) == 2
    assert "Opcion no reconocida para nexo extras: --bogus" in capsys.readouterr().out
    assert main._run_extras_cli(["explode"]) == 2
    assert main._run_extras_cli(["install", "a", "b"]) == 2
    assert main._run_extras_cli(["verify"]) == 2
    assert "requiere un id o ruta" in capsys.readouterr().out
    extras.fail_with = KeyError("demo")
    assert main._run_extras_cli(["verify", "demo"]) == 1
    assert "Operacion de extras rechazada" in capsys.readouterr().out
    assert main._run_extras_cli(["verify", "demo", "--json"]) == 1
    assert "error" in json.loads(capsys.readouterr().out)


def test_extras_via_main_dispatch(extras: type[_FakeExtraManager]) -> None:
    assert _exit_code(["extras", "list"]) == 0


# ---------------------------------------------------------------- skills


class _FakeSkills:
    enabled: dict[str, bool] = {}
    fail_with: Exception | None = None
    removed: list[str] = []


def _install_fake_skills(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeSkills.enabled = {}
    _FakeSkills.fail_with = None
    _FakeSkills.removed = []

    class StateStore:
        def __init__(self, workspace: Path) -> None:
            pass

        def enabled(self, skill_id: str, *, source: str = "builtin") -> bool:
            return _FakeSkills.enabled.get(skill_id, False)

        def set_enabled(self, skill_id: str, enabled: bool) -> None:
            _FakeSkills.enabled[skill_id] = enabled

    class Installer:
        def __init__(self, workspace: Path) -> None:
            pass

        def install(self, path: Path, *, expected_sha256: str = "") -> dict[str, Any]:
            return {"id": "nueva", "digest_sha256": expected_sha256 or "d1"}

        def remove(self, skill_id: str) -> None:
            _FakeSkills.removed.append(skill_id)

    def load_skill(workspace: Path, skill_id: str) -> _Record:
        if _FakeSkills.fail_with is not None:
            raise _FakeSkills.fail_with
        return _Record(
            {
                "id": skill_id,
                "name": "Revisor",
                "version": "1.0",
                "source": "builtin",
                "digest_sha256": "aa",
                "tools": [],
            }
        )

    catalog = {
        "schema": "nexo.skill_catalog",
        "entries": [{"id": "review", "version": "1.0", "status": "verified", "description": "Revisa"}],
    }
    monkeypatch.setattr("nexo.skills.SkillStateStore", StateStore)
    monkeypatch.setattr("nexo.skills.SkillInstaller", Installer)
    monkeypatch.setattr("nexo.skills.load_skill", load_skill)
    monkeypatch.setattr("nexo.skills.discover_skill_catalog", lambda workspace: catalog)


def test_skills_list_info_verify_enable_disable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_fake_skills(monkeypatch)
    ws = ["--workspace", str(tmp_path)]
    assert main._run_skills_cli([*ws]) == 0
    assert "- review 1.0 [verified; disabled] Revisa" in capsys.readouterr().out
    assert main._run_skills_cli(["enable", "review", *ws]) == 0
    assert "Skill review habilitada." in capsys.readouterr().out
    assert main._run_skills_cli(["list", "--json", *ws]) == 0
    assert json.loads(capsys.readouterr().out)["entries"][0]["enabled"] is True
    assert main._run_skills_cli(["disable", "review", *ws]) == 0
    assert "deshabilitada" in capsys.readouterr().out
    assert main._run_skills_cli(["info", "review", *ws]) == 0
    out = capsys.readouterr().out
    assert "Revisor (review) 1.0" in out and "- tools: ninguna" in out
    assert main._run_skills_cli(["verify", "review", *ws]) == 0
    assert "Skill verificada: review (aa)" in capsys.readouterr().out


def test_skills_install_remove_and_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_fake_skills(monkeypatch)
    ws = [f"--workspace={tmp_path}"]
    assert main._run_skills_cli(["install", "skill.zip", "--sha256", "beef", *ws]) == 0
    assert "Skill instalada y verificada: nueva (beef)" in capsys.readouterr().out
    assert main._run_skills_cli(["remove", "nueva", *ws]) == 0
    assert _FakeSkills.removed == ["nueva"]
    assert main._run_skills_cli(["info", *ws]) == 2
    assert "requiere un id de Skill" in capsys.readouterr().out
    assert main._run_skills_cli(["explode", *ws]) == 2
    _FakeSkills.fail_with = KeyError("no existe")
    assert main._run_skills_cli(["info", "x", *ws]) == 1
    assert "Operacion de Skills rechazada" in capsys.readouterr().out
    assert main._run_skills_cli(["info", "x", "--json", *ws]) == 1
    assert "error" in json.loads(capsys.readouterr().out)


def test_skills_rejects_unknown_flag_even_with_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Regresion: con --workspace presente, una opcion desconocida se aceptaba en silencio.
    _install_fake_skills(monkeypatch)
    assert main._run_skills_cli(["list", "--workspace", str(tmp_path), "--bogus"]) == 2
    assert "Opcion no reconocida para nexo skills: --bogus" in capsys.readouterr().out
    assert main._run_skills_cli(["--bogus"]) == 2


def test_skills_default_workspace_comes_from_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_fake_skills(monkeypatch)
    monkeypatch.setattr(main, "Settings", lambda: SimpleNamespace(workspace_path=tmp_path), raising=False)
    assert _exit_code(["skills"]) == 0
    assert "Skills disponibles" in capsys.readouterr().out


# ---------------------------------------------------------------- license


class _LicenseStatus:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def to_dict(self) -> dict[str, Any]:
        return dict(self._payload)


class _FakeLicenseService:
    fail_with: Exception | None = None

    def status(self) -> _LicenseStatus:
        return _LicenseStatus({"edition": "community", "valid": False})

    def activation_request(self) -> dict[str, Any]:
        return {"fingerprint": "fp-1"}

    def import_license_text(self, raw: str) -> _LicenseStatus:
        if type(self).fail_with is not None:
            raise type(self).fail_with
        return _LicenseStatus({"edition": "pro", "valid": True, "raw_len": len(raw)})

    def clear_license(self, token: str) -> dict[str, Any]:
        return {"cleared": token == "BORRAR"}


@pytest.fixture
def license_service(monkeypatch: pytest.MonkeyPatch) -> type[_FakeLicenseService]:
    _FakeLicenseService.fail_with = None
    monkeypatch.setattr(main, "default_license_service", _FakeLicenseService, raising=False)
    monkeypatch.setattr(
        "nexo.commands.license_commands.render_license_status",
        lambda payload, **kwargs: f"STATUS {payload}",
    )
    monkeypatch.setattr(
        "nexo.commands.license_commands.render_activation_request",
        lambda payload, **kwargs: f"ACTIVATION {payload}",
    )
    return _FakeLicenseService


def test_license_status_activation_and_clear(
    license_service: type[_FakeLicenseService], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main._run_license_cli([]) == 0
    assert "STATUS" in capsys.readouterr().out
    assert main._run_license_cli(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["edition"] == "community"
    for action in ("activation", "fingerprint"):
        assert main._run_license_cli([action]) == 0
        assert "ACTIVATION" in capsys.readouterr().out
    assert main._run_license_cli(["activation", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"fingerprint": "fp-1"}
    assert main._run_license_cli(["clear", "BORRAR"]) == 0
    assert "Licencia local limpiada." in capsys.readouterr().out
    assert main._run_license_cli(["clear"]) == 0
    assert "No habia licencia local." in capsys.readouterr().out
    assert main._run_license_cli(["clear", "x", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"cleared": False}


def test_license_import_paths(
    license_service: type[_FakeLicenseService], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lic = tmp_path / "lic.json"
    lic.write_text("{}", encoding="utf-8")
    assert main._run_license_cli(["import", str(lic)]) == 0
    assert "Licencia importada." in capsys.readouterr().out
    assert main._run_license_cli(["import", str(lic), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["edition"] == "pro"
    assert main._run_license_cli(["import"]) == 2
    assert "Uso: nexo license import" in capsys.readouterr().out
    assert main._run_license_cli(["import", "--json"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
    assert main._run_license_cli(["import", str(tmp_path / "no.json")]) == 1
    assert "No encontre el archivo de licencia" in capsys.readouterr().out
    license_service.fail_with = ValueError("firma invalida")
    assert main._run_license_cli(["import", str(lic)]) == 1
    assert "Licencia rechazada: firma invalida" in capsys.readouterr().out
    license_service.fail_with = PermissionError("denegado")
    assert main._run_license_cli(["import", str(lic), "--json"]) == 1
    assert "No pude leer/escribir la licencia" in json.loads(capsys.readouterr().out)["error"]


def test_license_usage_errors(license_service: type[_FakeLicenseService], capsys: pytest.CaptureFixture[str]) -> None:
    assert main._run_license_cli(["--bogus"]) == 2
    assert "Opcion no reconocida para nexo license: --bogus" in capsys.readouterr().out
    assert main._run_license_cli(["--bogus", "--json"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
    assert main._run_license_cli(["status", "extra"]) == 2
    assert "recibio argumentos extra" in capsys.readouterr().out
    assert main._run_license_cli(["explode"]) == 2
    assert "Para limpiar: nexo license clear" in capsys.readouterr().out
    assert main._run_license_cli(["explode", "--json"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
    assert _exit_code(["license", "status"]) == 0


# ---------------------------------------------------------------- update


class _FakeUpdater:
    calls: list[tuple[str, Any]] = []
    fail_with: Exception | None = None

    def __init__(self, install_root: Path, *, current_version: str) -> None:
        type(self).calls.append(("init", install_root))

    def inspect(self, archive: Path, manifest: Path) -> _LicenseStatus:
        if type(self).fail_with is not None:
            raise type(self).fail_with
        return _LicenseStatus({"version": "9.9.9"})

    def apply(self, archive: Path, manifest: Path, *, allow_unsigned_experimental: bool) -> None:
        type(self).calls.append(("apply", allow_unsigned_experimental))

    def rollback(self, version: str) -> None:
        type(self).calls.append(("rollback", version))


@pytest.fixture
def updater(monkeypatch: pytest.MonkeyPatch) -> type[_FakeUpdater]:
    _FakeUpdater.calls = []
    _FakeUpdater.fail_with = None
    monkeypatch.setattr("nexo.updater.ReleaseUpdater", _FakeUpdater)
    return _FakeUpdater


def test_update_check_apply_and_rollback(
    updater: type[_FakeUpdater], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    common = ["--archive", "a.zip", "--manifest=m.json", "--install-root", str(tmp_path)]
    assert main._run_update_cli(common) == 0
    assert "Update verified: 9.9.9" in capsys.readouterr().out
    monkeypatch.delenv("NEXO_EXPERIMENTAL_UNSIGNED_UPDATES", raising=False)
    assert main._run_update_cli(["apply", *common, "--allow-unsigned", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "applied"
    assert ("apply", False) in updater.calls, "sin la variable experimental no se permite unsigned"
    monkeypatch.setenv("NEXO_EXPERIMENTAL_UNSIGNED_UPDATES", "1")
    assert main._run_update_cli(["apply", *common, "--allow-unsigned"]) == 0
    assert ("apply", True) in updater.calls
    capsys.readouterr()
    assert main._run_update_cli(["rollback", "1.0.0", "--install-root", str(tmp_path)]) == 0
    assert "Update rolled_back: 1.0.0" in capsys.readouterr().out


def test_update_usage_and_errors(updater: type[_FakeUpdater], capsys: pytest.CaptureFixture[str]) -> None:
    assert main._run_update_cli(["--bogus"]) == 2
    assert "Opcion no reconocida para nexo update: --bogus" in capsys.readouterr().out
    assert main._run_update_cli(["--archive"]) == 2
    assert "--archive requiere un valor" in capsys.readouterr().out
    assert main._run_update_cli(["--manifest="]) == 2
    assert "--manifest requiere un valor" in capsys.readouterr().out
    assert main._run_update_cli(["explode"]) == 2
    assert main._run_update_cli(["check"]) == 2
    assert "requieren --archive y --manifest" in capsys.readouterr().out
    assert main._run_update_cli(["rollback"]) == 2
    assert "rollback requiere la version objetivo" in capsys.readouterr().out
    updater.fail_with = ValueError("firma rota")
    assert main._run_update_cli(["--archive", "a", "--manifest", "m"]) == 1
    assert "Update rechazado: firma rota" in capsys.readouterr().out
    assert main._run_update_cli(["--archive", "a", "--manifest", "m", "--json"]) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "firma rota"}


# ---------------------------------------------------------------- --setup-model


class _FakeModelManager:
    def __init__(self) -> None:
        self.selections: list[dict[str, Any]] = []
        self.profiles: list[tuple[str, dict[str, Any]]] = []

    def update_selection(self, **kwargs: Any) -> None:
        self.selections.append(kwargs)

    def update_profile(self, alias: str, payload: dict[str, Any]) -> None:
        self.profiles.append((alias, payload))

    def load_registry(self) -> str:
        return "registry"


class _FakeSetupEngine:
    last: _FakeSetupEngine | None = None

    def __init__(self, manager: _FakeModelManager | None) -> None:
        self.model_config_manager = manager
        self.reloaded: list[str] = []

    def _reload_model_registry(self, registry: str) -> None:
        self.reloaded.append(registry)


def _run_setup(monkeypatch: pytest.MonkeyPatch, answers: list[str], *, manager: bool = True, healthy: bool = True):
    engine = _FakeSetupEngine(_FakeModelManager() if manager else None)
    monkeypatch.setattr(main, "ChatbotEngine", SimpleNamespace(create=lambda: engine), raising=False)
    feed = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(feed))
    probes: list[str] = []

    class Provider:
        def __init__(self, *, alias: str, model: str, base_url: str) -> None:
            probes.append(base_url)

        def healthcheck(self) -> SimpleNamespace:
            return SimpleNamespace(available=healthy)

    monkeypatch.setattr(main, "LlamaCppProvider", Provider, raising=False)
    code = _exit_code(["--setup-model"])
    return code, engine, probes


def test_setup_model_auto_and_ollama(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    code, engine, _ = _run_setup(monkeypatch, ["9", "1"])
    assert code == 0
    assert engine.model_config_manager.selections == [{"mode": "auto"}]
    assert engine.reloaded == ["registry"]
    out = capsys.readouterr().out
    assert "Opcion invalida" in out and "Backend activo: automatico." in out
    code, engine, _ = _run_setup(monkeypatch, ["2"])
    assert engine.model_config_manager.selections == [{"mode": "manual", "default_backend": "local_default"}]


def test_setup_model_llamacpp_flows(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    code, engine, probes = _run_setup(monkeypatch, ["3", "2"])
    assert code == 0 and probes == [] and engine.model_config_manager.selections == []
    assert "Instrucciones:" in capsys.readouterr().out

    code, engine, probes = _run_setup(monkeypatch, ["3", "3", "", "2"], healthy=True)
    assert probes == ["http://127.0.0.1:8080"]
    alias, profile = engine.model_config_manager.profiles[0]
    assert alias == "local_cpp" and profile["performance_profile"] == "balanced"
    assert "Deteccion OK" in capsys.readouterr().out

    code, engine, probes = _run_setup(monkeypatch, ["3", "3", "http://10.0.0.2:9000", "4"], healthy=False)
    assert engine.model_config_manager.profiles[0][1]["base_url"] == "http://10.0.0.2:9000"
    assert "Deteccion incompleta" in capsys.readouterr().out

    code, engine, probes = _run_setup(monkeypatch, ["3", "1", "", "1"])
    assert probes == [] and engine.model_config_manager.selections[-1]["default_backend"] == "local_cpp"


def test_setup_model_cloud_and_missing_manager(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, engine, _ = _run_setup(monkeypatch, ["4", "", "modelo-x"])
    assert code == 0
    alias, profile = engine.model_config_manager.profiles[0]
    assert alias == "cloud_fallback" and profile["base_url"] == "https://api.openai.com/v1"
    assert profile["model"] == "modelo-x"
    assert "NEXO_ALLOW_CLOUD_FALLBACK=1" in capsys.readouterr().out
    code, _, _ = _run_setup(monkeypatch, [], manager=False)
    assert code == 1
    assert "No pude inicializar el configurador de modelos." in capsys.readouterr().out


def test_setup_model_rejects_combination(capsys: pytest.CaptureFixture[str]) -> None:
    assert _exit_code(["--setup-model", "doctor"]) == 2
    assert "--setup-model no se combina" in capsys.readouterr().out


# ---------------------------------------------------------------- doctor runner y daemon


def test_build_doctor_runner_falls_back_without_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(main, "prefetch_ollama_tags", lambda url: "GET", raising=False)
    monkeypatch.setattr(main, "DoctorRunner", lambda **kwargs: kwargs, raising=False)

    class BrokenStore:
        def get_or_create(self, conversation_id: str) -> Any:
            raise OSError("solo lectura")

    def broken_runtime(settings: Any) -> Any:
        raise RuntimeError("sin runtime")

    monkeypatch.setattr(main, "ConversationScopeStore", BrokenStore, raising=False)
    monkeypatch.setattr(main, "build_diagnostic_runtime", broken_runtime, raising=False)
    settings = SimpleNamespace(
        workspace_path=tmp_path, data_dir_name=".nexo_data", ollama_base_url="http://x", ollama_model="m"
    )
    kwargs = main._build_doctor_runner(settings)
    assert kwargs["workspace"] == tmp_path.resolve()
    assert kwargs["data_dir"] == (tmp_path / ".nexo_data").resolve()
    assert kwargs["conversation_scope"] is None and kwargs["requests_get"] == "GET"

    profile = SimpleNamespace(root_path=tmp_path, data_dir=tmp_path / "d")
    runtime = SimpleNamespace(
        project_context=SimpleNamespace(profile=profile),
        model_registry="mr",
        provider_registry="pr",
        selection_snapshot="ss",
        tool_registry="tr",
        tool_evidence_ledger="tl",
        graph_snapshot={"nodes": 1},
    )
    monkeypatch.setattr(main, "build_diagnostic_runtime", lambda settings: runtime, raising=False)
    monkeypatch.setattr(
        main, "ConversationScopeStore", lambda: SimpleNamespace(get_or_create=lambda cid: "scope"), raising=False
    )
    kwargs = main._build_doctor_runner(settings)
    assert kwargs["tool_registry"] == "tr" and kwargs["conversation_scope"] == "scope"


def test_daemon_thread_ticks_and_reports_failures(capsys: pytest.CaptureFixture[str]) -> None:
    import threading

    stop = threading.Event()
    warnings: list[str] = []

    def failing_tick() -> None:
        stop.set()
        raise RuntimeError("tick roto")

    engine = SimpleNamespace(background_tick=failing_tick, activity_logger=SimpleNamespace(warning=warnings.append))
    main._start_daemon_thread(engine, 1, stop).join(5)
    assert warnings == ["Daemon tick fallo: RuntimeError: tick roto"]

    stop = threading.Event()

    def runtime_tick() -> None:
        stop.set()
        raise ValueError("token=sk-ant-api03-aaaaaaaaaaaaaaaaaaaaaaaa")

    engine = SimpleNamespace(agent_runtime=SimpleNamespace(tick=runtime_tick))
    main._start_daemon_thread(engine, 1, stop).join(5)
    err = capsys.readouterr().err
    assert "[daemon] Daemon tick fallo: ValueError" in err
    assert "sk-ant-api03-aaaaaaaaaaaaaaaaaaaaaaaa" not in err


def test_headless_wait_returns_when_stop_is_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import signal
    import threading

    registered: list[Any] = []

    def fake_signal(sig: Any, handler: Any) -> None:
        registered.append(handler)
        if len(registered) == 2:
            raise ValueError("no main thread")

    monkeypatch.setattr(signal, "signal", fake_signal)
    stop = threading.Event()
    stop.set()
    main._run_headless_wait(stop, "Nexo")
    assert registered
    stop.clear()
    registered[0](2, None)
    assert stop.is_set()
    assert "modo headless activo" in capsys.readouterr().out


# ---------------------------------------------------------------- main(): subcomandos


def _settings(tmp_path: Path) -> Any:
    return lambda: SimpleNamespace(
        workspace_path=tmp_path, data_dir_name=".nexo_data", ollama_base_url="http://x", ollama_model="m"
    )


class _Report:
    def __init__(self, code: int = 0) -> None:
        self.code = code

    def to_dict(self) -> dict[str, Any]:
        return {"ok": True}

    def render_markdown(self) -> str:
        return "# informe"

    def render(self, **kwargs: Any) -> str:
        return "doctor ok"

    def exit_code_for(self, *, strict: bool) -> int:
        return self.code

    def run(self, **kwargs: Any) -> _Report:
        return self


def test_product_and_beta_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(main, "Settings", _settings(tmp_path), raising=False)
    monkeypatch.setattr(main, "_build_doctor_runner", lambda settings: _Report())
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr("nexo.beta_readiness.run_product_check", lambda **kw: seen.append(kw) or _Report(0))
    monkeypatch.setattr("nexo.beta_readiness.run_beta_check", lambda **kw: seen.append(kw) or _Report(1))
    assert _exit_code(["product-check", "--json", f"--out={tmp_path / 'out'}"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert seen[0]["strict_exit_code"] is True and seen[0]["out_dir"] == (tmp_path / "out").resolve()
    assert _exit_code(["beta-check"]) == 1
    assert "# informe" in capsys.readouterr().out
    assert seen[1]["strict_exit_code"] is False
    assert _exit_code(["beta-check", "--out="]) == 2
    assert "--out requiere un valor." in capsys.readouterr().out
    assert _exit_code(["beta-check", "extra"]) == 2
    assert "no acepta argumentos posicionales" in capsys.readouterr().out


def test_demo_init_status_ui_and_bridge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(main, "Settings", _settings(tmp_path), raising=False)

    def fake_demo(*, project_root: Path, out_dir: Any, decision: str) -> _Report:
        if decision == "maybe":
            raise ValueError("decision invalida")
        return _Report()

    monkeypatch.setattr("nexo.beta_readiness.run_demo", fake_demo)
    assert _exit_code(["demo", "--decision", "reject"]) == 0
    assert "# informe" in capsys.readouterr().out
    assert _exit_code(["demo", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert _exit_code(["demo", "--decision", "maybe"]) == 2
    assert "decision invalida" in capsys.readouterr().out
    assert _exit_code(["demo", "--decision", "maybe", "--json"]) == 2
    assert "decision invalida" in json.loads(capsys.readouterr().out)["error"]

    def exists(path: Path) -> Path:
        raise FileExistsError("NEXO.md ya existe")

    monkeypatch.setattr(main, "create_nexo_instructions", exists, raising=False)
    assert _exit_code(["init"]) == 1
    assert "NEXO.md ya existe" in capsys.readouterr().out
    monkeypatch.setattr(main, "create_nexo_instructions", lambda path: path / "NEXO.md", raising=False)
    assert _exit_code(["init"]) == 0
    assert "NEXO.md creado" in capsys.readouterr().out
    assert _exit_code(["init", "x"]) == 2
    assert "nexo init no acepta argumentos" in capsys.readouterr().out

    monkeypatch.setenv("NEXO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("NEXO_DATA_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("NEXO_DATA_DIR", raising=False)
    monkeypatch.delenv("CHATBOT_DATA_DIR", raising=False)
    assert _exit_code(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["queued_count"] == 0 and payload["dashboard_url_hint_status"] == "unverified"
    assert _exit_code(["status", "x"]) == 2

    monkeypatch.setattr("nexo.terminal_face.run_terminal_face", lambda: 7)
    assert _exit_code(["ui"]) == 7
    assert _exit_code(["ui", "x"]) == 2
    monkeypatch.setattr("nexo.bridge.run_stdio_bridge", lambda args: 5 if args == ["--workspace", "w"] else 0)
    assert _exit_code(["bridge", "--workspace", "w"]) == 5


def test_doctor_text_and_global_usage_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(main, "Settings", _settings(tmp_path), raising=False)
    monkeypatch.setattr(main, "_build_doctor_runner", lambda settings: _Report(3))
    assert _exit_code(["doctor", "--strict"]) == 3
    assert "doctor ok" in capsys.readouterr().out
    assert _exit_code(["--help", "x"]) == 2
    assert _exit_code(["--version", "x"]) == 2
    assert _exit_code(["volar"]) == 2
    assert "Comando desconocido: volar." in capsys.readouterr().out
    assert _exit_code(["run", "doctor"]) == 2
    assert "nexo run no acepta argumentos posicionales" in capsys.readouterr().out
    assert _exit_code(["--tick-interval=5"]) == 2
    assert "--tick-interval requiere --daemon" in capsys.readouterr().out


# ---------------------------------------------------------------- main(): run, daemon y HTTP


class _Tty:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def _patch_run(monkeypatch: pytest.MonkeyPatch, *, stdin_tty: bool) -> list[str]:
    events: list[str] = []
    engine = SimpleNamespace(
        settings=SimpleNamespace(bot_name="Nexo"),
        agent_runtime="rt",
        code_graph=SimpleNamespace(ensure_build_started=lambda: events.append("graph-start")),
        close=lambda: events.append("engine-close"),
    )
    monkeypatch.setattr(main, "_create_cli_engine", lambda: engine)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("el host no debe leer stdin"))
    monkeypatch.setattr(main.sys, "stdin", _Tty(stdin_tty))
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: stdin_tty)
    monkeypatch.setattr(
        main, "_start_daemon_thread", lambda engine, interval, stop: events.append(f"daemon:{interval}")
    )
    monkeypatch.setattr(main, "_run_headless_wait", lambda stop, bot: events.append("headless"))
    monkeypatch.setattr(main, "_stop_http_server", lambda server: events.append("http-stop"))
    monkeypatch.setattr("nexo.commands.proc_commands.stop_all_managers", lambda: 2)
    return events


@pytest.mark.parametrize("stdin_tty", [False, True])
def test_run_daemon_with_http_headless(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stdin_tty: bool
) -> None:
    events = _patch_run(monkeypatch, stdin_tty=stdin_tty)
    monkeypatch.delenv("NEXO_HTTP_TOKEN", raising=False)
    monkeypatch.setattr("nexo.http_server.generate_ephemeral_token", lambda: "tok-123")
    started: list[dict[str, Any]] = []

    def start_server(runtime: Any, **kwargs: Any) -> Any:
        started.append(kwargs)
        return SimpleNamespace(server_address=("127.0.0.1", 7654))

    monkeypatch.setattr("nexo.http_server.start_server", start_server)
    main.main(["run", "--daemon", "--tick-interval", "5", "--http-port", "0"])
    out = capsys.readouterr().out
    assert events == ["graph-start", "daemon:5", "headless", "http-stop", "engine-close"]
    assert started[0]["auth_token"] == "tok-123"
    assert "HTTP API escuchando en 127.0.0.1:7654." in out and "tok-123" in out
    assert "Console web en http://127.0.0.1:7654/console (dashboard read-only en /dashboard)." in out
    assert "token de sesion HTTP (cabecera" in out
    assert "para conversar usa nexo ui en otra terminal" in out
    assert "Procesos de fondo detenidos: 2" in out


def test_run_http_with_env_token_and_tty_is_headless(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    events = _patch_run(monkeypatch, stdin_tty=True)
    monkeypatch.setenv("NEXO_HTTP_TOKEN", "fijo")
    started: list[dict[str, Any]] = []

    def start_server(runtime: Any, **kwargs: Any) -> Any:
        started.append(kwargs)
        return SimpleNamespace(server_address=None)

    monkeypatch.setattr("nexo.http_server.start_server", start_server)
    monkeypatch.setattr("nexo.http_server.generate_ephemeral_token", lambda: pytest.fail("el token ya esta fijado"))
    main.main(["--http-port", "8123"])
    out = capsys.readouterr().out
    assert "autenticacion HTTP via NEXO_HTTP_TOKEN" in out
    assert "fijo" not in out
    assert started[0]["auth_token"] == ""
    assert events == ["graph-start", "headless", "http-stop", "engine-close"]


def test_run_http_port_in_use_is_actionable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    events = _patch_run(monkeypatch, stdin_tty=False)
    stops: list[Any] = []
    monkeypatch.setattr(main, "_start_daemon_thread", lambda engine, interval, stop: stops.append(stop))

    def busy(runtime: Any, **kwargs: Any) -> Any:
        raise OSError("address in use")

    monkeypatch.setattr("nexo.http_server.start_server", busy)
    assert _exit_code(["run", "--daemon", "--http-port", "8123"]) == 2
    assert stops[0].is_set()
    assert events == ["graph-start", "engine-close"]
    assert "no se pudo abrir el puerto 8123" in capsys.readouterr().err


@pytest.mark.parametrize("args", [[], ["run"]])
def test_interactive_tty_launches_terminal_face(monkeypatch: pytest.MonkeyPatch, args: list[str]) -> None:
    _patch_run(monkeypatch, stdin_tty=True)
    monkeypatch.setattr(main.sys, "stdout", _Tty(True))
    monkeypatch.setattr("nexo.terminal_face.should_auto_launch_terminal_face", lambda: True)
    monkeypatch.setattr("nexo.terminal_face.run_terminal_face", lambda: 7)
    monkeypatch.setattr(main, "_create_cli_engine", lambda: pytest.fail("Textual debe crear el engine"))
    assert _exit_code(args) == 7


@pytest.mark.parametrize(
    "stdin_tty,stdout_tty,textual", [(False, True, True), (True, False, True), (True, True, False)]
)
@pytest.mark.parametrize("args", [[], ["run"]])
def test_run_requires_interactive_textual_without_constructing_engine(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stdin_tty: bool,
    stdout_tty: bool,
    textual: bool,
    args: list[str],
) -> None:
    monkeypatch.setattr(main.sys, "stdin", _Tty(stdin_tty))
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: stdout_tty)
    monkeypatch.setattr("nexo.terminal_face.should_auto_launch_terminal_face", lambda: textual)
    monkeypatch.setattr("nexo.terminal_face.run_terminal_face", lambda **_: pytest.fail("no debe abrir la TUI"))
    monkeypatch.setattr(main, "_create_cli_engine", lambda: pytest.fail("no debe construir el engine"))
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("no debe leer stdin"))
    assert _exit_code(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "nexo run necesita una terminal interactiva" in captured.err
    assert "extra [tui] (textual)" in captured.err
    assert "instala nexo[tui]" in captured.err
    assert "nexo ui" in captured.err and "nexo exec" in captured.err


@pytest.mark.parametrize("stdin_tty", [False, True])
def test_run_daemon_without_http_is_headless(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stdin_tty: bool
) -> None:
    events = _patch_run(monkeypatch, stdin_tty=stdin_tty)
    main.main(["run", "--daemon"])
    assert events == ["graph-start", "daemon:30", "headless", "engine-close"]
    out = capsys.readouterr().out
    assert "Modo daemon activo (tick cada 30s)." in out
    assert "para conversar usa nexo ui en otra terminal" in out


@pytest.mark.parametrize("daemon,http_port,expected", [(False, None, False), (True, None, True), (False, 0, True)])
def test_should_run_headless_depends_only_on_services(daemon: bool, http_port: int | None, expected: bool) -> None:
    assert main._should_run_headless(daemon, http_port) is expected


@pytest.mark.parametrize("failure", [None, RuntimeError("espera fallida"), KeyboardInterrupt()])
def test_service_host_stops_resources_when_wait_ends(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException | None
) -> None:
    events = _patch_run(monkeypatch, stdin_tty=True)
    stops: list[Any] = []

    def wait(stop: Any, bot: str) -> None:
        assert bot == "Nexo" and not stop.is_set()
        stops.append(stop)
        if failure is not None:
            raise failure

    def stop_managers() -> int:
        assert stops[0].is_set()
        events.append("proc-stop")
        return 0

    monkeypatch.setattr(main, "_run_headless_wait", wait)
    monkeypatch.setattr("nexo.commands.proc_commands.stop_all_managers", stop_managers)
    monkeypatch.setattr("nexo.http_server.start_server", lambda *args, **kwargs: object())
    if failure is None:
        main.main(["run", "--http-port", "8123"])
    else:
        with pytest.raises(type(failure)) as raised:
            main.main(["run", "--http-port", "8123"])
        assert raised.value is failure
    assert stops[0].is_set()
    assert events == ["graph-start", "proc-stop", "http-stop", "engine-close"]


def test_service_host_cleanup_failures_do_not_mask_wait_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    events = _patch_run(monkeypatch, stdin_tty=True)
    engine = main._create_cli_engine()

    def fail() -> None:
        raise RuntimeError("limpieza fallida")

    def wait(stop: Any, bot: str) -> None:
        raise ValueError("espera fallida")

    engine.close = fail
    monkeypatch.setattr(main, "_run_headless_wait", wait)
    monkeypatch.setattr("nexo.commands.proc_commands.stop_all_managers", fail)
    with pytest.raises(ValueError, match="espera fallida"):
        main.main(["run", "--daemon"])
    assert events == ["graph-start", "daemon:30"]
    assert "No se pudieron cerrar todas las conexiones MCP." in capsys.readouterr().err
