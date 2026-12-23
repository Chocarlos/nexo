"""F2.10: precedencia de nombres visibles nuevos frente a los heredados de `chatbot`."""

from __future__ import annotations

from pathlib import Path

from nexo import data_paths as dp


def test_new_install_uses_nexo_data(tmp_path: Path) -> None:
    assert dp.resolve_data_dir_name(tmp_path, environ={}) == ".nexo_data"
    assert dp.workspace_data_dir(tmp_path, environ={}) == tmp_path / ".nexo_data"
    assert not (tmp_path / ".nexo_data").exists(), "resolver no crea carpetas"


def test_existing_legacy_dir_keeps_being_used(tmp_path: Path) -> None:
    (tmp_path / ".chatbot_data").mkdir()
    assert dp.resolve_data_dir_name(tmp_path, environ={}) == ".chatbot_data"
    assert not (tmp_path / ".nexo_data").exists()


def test_both_dirs_legacy_wins(tmp_path: Path) -> None:
    # Documentado: con ambas gana la heredada (alli esta el estado real) y el
    # doctor avisa de que .nexo_data se ignora.
    (tmp_path / ".chatbot_data").mkdir()
    (tmp_path / ".nexo_data").mkdir()
    assert dp.resolve_data_dir_name(tmp_path, environ={}) == ".chatbot_data"


def test_explicit_env_wins_and_nexo_beats_chatbot(tmp_path: Path) -> None:
    (tmp_path / ".chatbot_data").mkdir()
    assert dp.resolve_data_dir_name(tmp_path, environ={"CHATBOT_DATA_DIR": ".viejo"}) == ".viejo"
    env = {"CHATBOT_DATA_DIR": ".viejo", "NEXO_DATA_DIR": ".nuevo"}
    assert dp.resolve_data_dir_name(tmp_path, environ=env) == ".nuevo"
    assert dp.resolve_data_dir_name(tmp_path, environ={"NEXO_DATA_DIR": "  "}) == ".chatbot_data"


def test_env_value_precedence() -> None:
    assert dp.env_value("WORKSPACE", "x", environ={}) == "x"
    assert dp.env_value("WORKSPACE", environ={"CHATBOT_WORKSPACE": "a"}) == "a"
    assert dp.env_value("WORKSPACE", environ={"CHATBOT_WORKSPACE": "a", "NEXO_WORKSPACE": "b"}) == "b"
    assert dp.env_value("WORKSPACE", environ={"NEXO_WORKSPACE": ""}) == ""
    assert dp.legacy_env_names_in_use({"CHATBOT_A": "1", "NEXO_B": "2"}) == ("CHATBOT_A",)


def test_adopt_legacy_only_for_default_name(tmp_path: Path) -> None:
    assert dp.adopt_legacy_data_dir_name(tmp_path, ".nexo_data", environ={}) == ".nexo_data"
    (tmp_path / ".chatbot_data").mkdir()
    assert dp.adopt_legacy_data_dir_name(tmp_path, ".nexo_data", environ={}) == ".chatbot_data"
    assert dp.adopt_legacy_data_dir_name(tmp_path, ".custom", environ={}) == ".custom"
    env = {"NEXO_DATA_DIR": ".nexo_data"}
    assert dp.adopt_legacy_data_dir_name(tmp_path, ".nexo_data", environ=env) == ".nexo_data"


def test_plugins_dir_fallback(tmp_path: Path) -> None:
    assert dp.workspace_plugins_dir(tmp_path) == tmp_path / "nexo_plugins"
    (tmp_path / "chatbot_plugins").mkdir()
    assert dp.workspace_plugins_dir(tmp_path) == tmp_path / "chatbot_plugins"
    (tmp_path / "nexo_plugins").mkdir()
    assert dp.workspace_plugins_dir(tmp_path) == tmp_path / "nexo_plugins"
