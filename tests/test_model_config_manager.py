from __future__ import annotations

from pathlib import Path

import pytest

from nexo.config import Settings
from nexo.model_config_manager import (
    ModelConfigManager,
    _deep_merge_dicts,
    parse_advanced_value,
)


def _manager(tmp_path: Path, *, models_file: str = "models.yaml") -> ModelConfigManager:
    project_root = tmp_path / "proj"
    data_dir = tmp_path / "data"
    project_root.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(workspace_path=project_root, models_file=Path(models_file))
    return ModelConfigManager.from_settings(settings, project_root=project_root, data_dir=data_dir)


# ---------------------------------------------------------------------------
# _deep_merge_dicts
# ---------------------------------------------------------------------------


def test_deep_merge_recurses_into_nested_dicts() -> None:
    base = {"a": {"x": 1, "y": 2}, "b": 1}
    override = {"a": {"y": 20, "z": 30}, "c": 3}
    merged = _deep_merge_dicts(base, override)
    assert merged == {"a": {"x": 1, "y": 20, "z": 30}, "b": 1, "c": 3}
    # No muta los originales.
    assert base == {"a": {"x": 1, "y": 2}, "b": 1}


def test_deep_merge_override_replaces_non_dict() -> None:
    base = {"a": {"x": 1}}
    override = {"a": "scalar"}
    assert _deep_merge_dicts(base, override) == {"a": "scalar"}


# ---------------------------------------------------------------------------
# from_settings
# ---------------------------------------------------------------------------


def test_from_settings_resolves_relative_models_file(tmp_path: Path) -> None:
    mgr = _manager(tmp_path, models_file="models.yaml")
    assert mgr.defaults_file == (tmp_path / "proj" / "models.yaml").resolve()
    assert mgr.user_file == (tmp_path / "proj" / "user_models.yaml").resolve()
    assert mgr.data_user_file == (tmp_path / "data" / "config" / "user_models.yaml").resolve()


def test_from_settings_keeps_absolute_models_file(tmp_path: Path) -> None:
    abs_models = (tmp_path / "elsewhere" / "models.yaml").resolve()
    project_root = tmp_path / "proj"
    data_dir = tmp_path / "data"
    project_root.mkdir()
    data_dir.mkdir()
    settings = Settings(workspace_path=project_root, models_file=abs_models)
    mgr = ModelConfigManager.from_settings(settings, project_root=project_root, data_dir=data_dir)
    assert mgr.defaults_file == abs_models


# ---------------------------------------------------------------------------
# load_registry (sin archivos -> fallback)
# ---------------------------------------------------------------------------


def test_load_registry_without_files_uses_fallback(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    registry = mgr.load_registry()
    assert registry is not None
    # Sin archivos no hay errores de carga.
    assert mgr.last_load_errors == ()


def test_load_registry_without_local_models_uses_packaged_defaults(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    registry = mgr.load_registry()

    assert registry.local_default.model == "deepseek-coder-v2:16b"
    assert registry.cloud_fallback.provider == "openai_compatible"
    assert registry.source_files == ("package:nexo.defaults/models.yaml",)


# ---------------------------------------------------------------------------
# update_selection / update_profile / update_advanced (persist vs session)
# ---------------------------------------------------------------------------


def test_update_selection_persists_to_user_file(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    path = mgr.update_selection(mode="MANUAL", default_backend="local_default", persist=True)
    assert path == mgr.user_file
    assert mgr.user_file.exists()
    payload, _, _ = mgr._merged_payload()
    selection = payload["model_selection"]
    assert isinstance(selection, dict)
    assert selection["mode"] == "manual"  # normalizado a minusculas
    assert selection["default_backend"] == "local_default"


def test_update_selection_session_only_does_not_write(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    mgr.update_selection(allow_runtime_switching=False, fallback_order=("a", "b"), persist=False)
    assert not mgr.user_file.exists()
    assert mgr.session_overrides["model_selection"]["allow_runtime_switching"] is False
    assert mgr.session_overrides["model_selection"]["fallback_order"] == ["a", "b"]


def test_update_profile_persists_and_session(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    mgr.update_profile("local_default", {"model": "llama3.1"}, persist=True)
    payload, _, _ = mgr._merged_payload()
    assert payload["local_default"]["model"] == "llama3.1"

    mgr2 = _manager(tmp_path)
    mgr2.update_profile("cloud", {"model": "gpt-x"}, persist=False)
    # persist=False solo afecta overrides de sesión, nunca el archivo en disco.
    assert "cloud" not in mgr2.user_file.read_text(encoding="utf-8")
    assert mgr2.session_overrides["cloud"]["model"] == "gpt-x"


def test_update_advanced_nested_structure(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    mgr.update_advanced("local_default", "temperature", 0.2, persist=True)
    payload, _, _ = mgr._merged_payload()
    assert payload["local_default"]["advanced"]["temperature"] == 0.2

    mgr.update_advanced("local_default", "top_p", 0.9, persist=False)
    assert mgr.session_overrides["local_default"]["advanced"]["top_p"] == 0.9


# ---------------------------------------------------------------------------
# session overrides
# ---------------------------------------------------------------------------


def test_set_and_clear_session_overrides(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    mgr.set_session_override({"local_default": {"model": "a"}})
    mgr.set_session_override({"local_default": {"base_url": "http://x"}})
    assert mgr.session_overrides["local_default"] == {"model": "a", "base_url": "http://x"}
    mgr.clear_session_overrides()
    assert mgr.session_overrides == {}


def test_describe_sources_reports_paths(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    described = mgr.describe_sources()
    assert described["defaults_file"] == str(mgr.defaults_file)
    assert described["user_file"] == str(mgr.user_file)
    assert described["data_user_file"] == str(mgr.data_user_file)
    assert described["load_errors"] == []


# ---------------------------------------------------------------------------
# _merged_payload precedence
# ---------------------------------------------------------------------------


def test_merged_payload_precedence_user_over_defaults(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    mgr.defaults_file.write_text(
        "local_default:\n  provider: ollama\n  model: base\n  enabled: true\n", encoding="utf-8"
    )
    mgr.user_file.write_text("local_default:\n  model: user\n", encoding="utf-8")
    payload, sources, errors = mgr._merged_payload()
    assert payload["local_default"]["model"] == "user"
    assert payload["local_default"]["enabled"] is True
    assert str(mgr.defaults_file) in sources
    assert str(mgr.user_file) in sources
    assert errors == ()


def test_merged_payload_session_override_wins(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    mgr.user_file.write_text("local_default:\n  model: user\n", encoding="utf-8")
    mgr.set_session_override({"local_default": {"model": "session"}})
    payload, _, _ = mgr._merged_payload()
    assert payload["local_default"]["model"] == "session"


def test_merged_payload_corrupt_user_file_recorded_as_error(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    # YAML invalido en archivo no-defaults -> se registra como error, no lanza.
    mgr.user_file.write_text("local_default:\n  model: [unclosed\n", encoding="utf-8")
    payload, sources, errors = mgr._merged_payload()
    assert errors  # se capturó el error
    assert str(mgr.user_file) not in sources


def test_user_file_unknown_fields_are_recorded_as_load_errors(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    mgr.defaults_file.write_text(
        "local_default:\n  provider: ollama\n  model: base\n  enabled: true\n", encoding="utf-8"
    )
    mgr.user_file.write_text("local_default:\n  model: user\n  typo_field: ignored\n", encoding="utf-8")

    registry = mgr.load_registry()

    assert registry.get("local_default").model == "base"
    assert any("campo(s) desconocidos" in error for error in registry.load_errors)
    assert str(mgr.user_file) not in registry.source_files


def test_persistent_update_refuses_to_overwrite_invalid_user_file(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    bad_text = "local_default:\n  model: user\n  typo_field: ignored\n"
    mgr.user_file.write_text(bad_text, encoding="utf-8")

    with pytest.raises(ValueError, match="No se puede actualizar user_models.yaml"):
        mgr.update_selection(mode="manual", persist=True)

    assert mgr.user_file.read_text(encoding="utf-8") == bad_text


def test_persistent_update_uses_atomic_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import nexo.model_config_manager as mcm

    writes: list[tuple[Path, str]] = []

    def fake_atomic_write(target: Path, content: str, **_: object) -> None:
        writes.append((target, content))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    monkeypatch.setattr(mcm, "atomic_write_text", fake_atomic_write)
    mgr = _manager(tmp_path)

    mgr.update_selection(mode="manual", persist=True)

    assert writes
    assert writes[0][0] == mgr.user_file
    assert "model_selection" in writes[0][1]


def test_corrupt_defaults_file_raises(tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    # El archivo de defaults se valida (a diferencia de user/data): un perfil con
    # un campo desconocido hace que _validate_profiles_payload lance ValueError.
    mgr.defaults_file.write_text(
        "local_default:\n  provider: ollama\n  model: x\n  campo_desconocido: 1\n", encoding="utf-8"
    )
    with pytest.raises(ValueError):
        mgr._merged_payload()


# ---------------------------------------------------------------------------
# _env_overrides
# ---------------------------------------------------------------------------


def test_env_overrides_model_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXO_MODEL_SELECTION_MODE", "Auto")
    monkeypatch.setenv("NEXO_DEFAULT_BACKEND", "cloud")
    monkeypatch.setenv("NEXO_ALLOW_RUNTIME_SWITCHING", "false")
    monkeypatch.setenv("NEXO_FALLBACK_ORDER", "a, b ,c")
    mgr = _manager(tmp_path)
    overrides = mgr._env_overrides()
    selection = overrides["model_selection"]
    assert selection["mode"] == "auto"
    assert selection["default_backend"] == "cloud"
    assert selection["allow_runtime_switching"] is False
    assert selection["fallback_order"] == ["a", "b", "c"]


def test_env_overrides_ollama_and_cpp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2")
    monkeypatch.setenv("NEXO_LOCAL_CPP_BASE_URL", "http://127.0.0.1:8080")
    monkeypatch.setenv("NEXO_LOCAL_CPP_MODEL", "qwen")
    mgr = _manager(tmp_path)
    overrides = mgr._env_overrides()
    assert overrides["local_default"]["model"] == "llama3.2"
    assert overrides["local_fast"]["model"] == "llama3.2"
    assert overrides["local_cpp"]["base_url"] == "http://127.0.0.1:8080"
    assert overrides["local_cpp"]["model"] == "qwen"


def test_env_overrides_empty_without_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "NEXO_MODEL_SELECTION_MODE",
        "NEXO_DEFAULT_BACKEND",
        "NEXO_ALLOW_RUNTIME_SWITCHING",
        "NEXO_FALLBACK_ORDER",
        "OLLAMA_MODEL",
        "NEXO_LOCAL_CPP_BASE_URL",
        "NEXO_LOCAL_CPP_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)
    mgr = _manager(tmp_path)
    assert mgr._env_overrides() == {}


# ---------------------------------------------------------------------------
# fallback YAML renderer (sin PyYAML)
# ---------------------------------------------------------------------------


def test_write_user_payload_fallback_renderer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import nexo.model_config_manager as mcm

    monkeypatch.setattr(mcm, "yaml", None)
    mgr = _manager(tmp_path)
    mgr.update_profile(
        "local_default",
        {"model": "with space", "enabled": True, "tags": ["x", "y"], "ratio": 0.5, "empty": None},
        persist=True,
    )
    text = mgr.user_file.read_text(encoding="utf-8")
    assert "local_default:" in text
    assert '"with space"' in text  # escapado por contener espacio
    assert "enabled: true" in text
    assert "- x" in text and "- y" in text
    assert "ratio: 0.5" in text


# ---------------------------------------------------------------------------
# parse_advanced_value
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("true", True),
        ("False", False),
        ("42", 42),
        ("3.14", 3.14),
        ("texto", "texto"),
        ("1.2.3", "1.2.3"),
    ],
)
def test_parse_advanced_value(raw: str, expected: object) -> None:
    assert parse_advanced_value(raw) == expected
    assert isinstance(parse_advanced_value(raw), type(expected))
