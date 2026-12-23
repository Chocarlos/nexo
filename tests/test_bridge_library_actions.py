"""library.action.* con engine real: instalar/retirar paquetes locales con aprobacion de un uso."""

from __future__ import annotations

import json
import zipfile

import pytest

from nexo import __version__
from nexo.core import ChatbotEngine
from nexo.extras import ExtraManager
from tests.test_bridge_graph import _Client
from tests.test_skill_install_transaction import source_bundle


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        (root / "app.py").write_text("x = 1\n", encoding="utf-8")
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    result = _Client(tmp_path, engine_factory=factory)
    yield result
    result.mux.close()


def _result(events):
    final = events[-1]
    assert final["type"] == "library.action.result", final
    return final["result"]


def _extra_zip(folder):
    archive = folder / "demo-extra.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "manifest.json",
            json.dumps({"id": "demo", "version": "1.0.0", "core_version": __version__, "description": "demo extra"}),
        )
        bundle.writestr("payload/data.txt", "ok")
    return archive


def test_skill_install_and_removal_need_the_exact_one_use_confirmation(client, tmp_path):
    outside = tmp_path / "downloads"
    outside.mkdir()
    archive = source_bundle(outside, kind="zip", skill_id="bridge-skill")
    root = tmp_path / "a"

    preview = _result(client.call("library.action.prepare", action="install_skill", archive_path=str(archive)))
    assert preview["status"] == "approval_required" and preview["item_id"] == "bridge-skill"
    assert preview["confirmation_token"] == "install_skill bridge-skill" and len(preview["digest_sha256"]) == 64
    assert "path" not in preview and not (root / "skills" / "bridge-skill").exists()

    wrong = client.call(
        "library.action.commit", approval_id=preview["approval_id"], confirmation_token="install_skill", approved=True
    )[-1]
    assert wrong["type"] == "error" and str(archive) not in wrong["message"]
    installed = _result(
        client.call(
            "library.action.commit",
            approval_id=preview["approval_id"],
            confirmation_token=preview["confirmation_token"],
            approved=True,
        )
    )
    assert installed["status"] == "installed" and installed["approval_id"] is None
    assert (root / "skills" / "bridge-skill" / "SKILL.md").is_file()
    skills = client.call("library.get")[-1]["library"]["skills"]["entries"]
    assert any(item["id"] == "bridge-skill" and item["source"] == "workspace" for item in skills)
    replay = client.call(
        "library.action.commit",
        approval_id=preview["approval_id"],
        confirmation_token=preview["confirmation_token"],
        approved=True,
    )[-1]
    assert replay["type"] == "error"

    removal = _result(client.call("library.action.prepare", action="remove_skill", item_id="bridge-skill"))
    assert removal["status"] == "approval_required" and removal["confirmation_token"] == "remove_skill bridge-skill"
    removed = _result(
        client.call(
            "library.action.commit",
            approval_id=removal["approval_id"],
            confirmation_token=removal["confirmation_token"],
            approved=True,
        )
    )
    assert removed["status"] == "removed" and not (root / "skills" / "bridge-skill").exists()
    skills = client.call("library.get")[-1]["library"]["skills"]["entries"]
    assert all(item["id"] != "bridge-skill" for item in skills)


def test_rejecting_changes_nothing_and_extras_follow_the_same_flow(client, tmp_path):
    outside = tmp_path / "downloads"
    outside.mkdir()
    archive = _extra_zip(outside)
    root = tmp_path / "a"
    preview = _result(client.call("library.action.prepare", action="install_extra", archive_path=str(archive)))
    rejected = _result(
        client.call(
            "library.action.commit",
            approval_id=preview["approval_id"],
            confirmation_token=preview["confirmation_token"],
            approved=False,
        )
    )
    assert rejected["status"] == "cancelled" and ExtraManager(root).list_installed() == ()

    preview = _result(client.call("library.action.prepare", action="install_extra", archive_path=str(archive)))
    archive.write_bytes(b"cambiado tras la vista previa")  # se instala el snapshot revisado, no el archivo actual
    installed = _result(
        client.call(
            "library.action.commit",
            approval_id=preview["approval_id"],
            confirmation_token=preview["confirmation_token"],
            approved=True,
        )
    )
    assert installed["status"] == "installed" and installed["digest_sha256"] == preview["digest_sha256"]
    [record] = ExtraManager(root).list_installed()
    assert record.manifest.extra_id == "demo"
    removal = _result(client.call("library.action.prepare", action="remove_extra", item_id="demo"))
    _result(
        client.call(
            "library.action.commit",
            approval_id=removal["approval_id"],
            confirmation_token=removal["confirmation_token"],
            approved=True,
        )
    )
    assert ExtraManager(root).list_installed() == ()


@pytest.mark.parametrize(
    ("kind", "args"),
    [
        ("library.action.prepare", {"action": "install_skill", "archive_path": "\\\\servidor\\x.zip"}),
        ("library.action.prepare", {"action": "install_skill", "archive_path": "/no/existe.zip"}),
        ("library.action.prepare", {"action": "install_skill", "archive_path": "/x.zip", "item_id": "a"}),
        ("library.action.prepare", {"action": "remove_skill", "item_id": "../x"}),
        ("library.action.prepare", {"action": "remove_skill", "item_id": "code-review"}),
        ("library.action.prepare", {"action": "run_shell", "item_id": "a"}),
        ("library.action.commit", {"approval_id": "x", "confirmation_token": "y", "approved": "si"}),
        ("library.action.commit", {"approval_id": "x", "confirmation_token": "y", "approved": True}),
    ],
)
def test_rejects_paths_ids_and_approvals_out_of_contract(client, kind, args):
    assert client.call(kind, **args)[-1]["type"] == "error"


def test_busy_engine_is_reported_with_a_stable_code_and_no_package_data(client, tmp_path):
    client.call("library.get")
    session = client.mux._sessions["a"]  # noqa: SLF001 - fuerza el estado ocupado sin lanzar un turno
    with session._lock:  # noqa: SLF001
        session._active_operation_id = "turno-en-curso"  # noqa: SLF001
    try:
        error = client.call("library.action.prepare", action="remove_skill", item_id="code-review")[-1]
        assert error["type"] == "error" and error["message"] == "library.action.prepare: engine_busy"
    finally:
        with session._lock:  # noqa: SLF001
            session._active_operation_id = None  # noqa: SLF001


def test_explicit_data_dir_outside_the_project_still_installs_and_removes(client, tmp_path, monkeypatch):
    """NEXO_DATA_DIR absoluto (perfil aislado de Desktop/QA): el estado vive fuera del proyecto y es valido."""

    monkeypatch.setenv("NEXO_DATA_DIR", str(tmp_path / "datos-externos"))
    outside = tmp_path / "downloads"
    outside.mkdir()
    archive = _extra_zip(outside)
    preview = _result(client.call("library.action.prepare", action="install_extra", archive_path=str(archive)))
    installed = _result(
        client.call(
            "library.action.commit",
            approval_id=preview["approval_id"],
            confirmation_token=preview["confirmation_token"],
            approved=True,
        )
    )
    assert installed["status"] == "installed"
    assert (tmp_path / "datos-externos" / "extras").is_dir() and not (tmp_path / "a" / ".nexo").exists()
    skill = source_bundle(outside, kind="zip", skill_id="data-dir-skill")
    preview = _result(client.call("library.action.prepare", action="install_skill", archive_path=str(skill)))
    _result(
        client.call(
            "library.action.commit",
            approval_id=preview["approval_id"],
            confirmation_token=preview["confirmation_token"],
            approved=True,
        )
    )
    removal = _result(client.call("library.action.prepare", action="remove_skill", item_id="data-dir-skill"))
    assert removal["status"] == "approval_required"


def test_skill_preview_redacts_tags_from_third_party_archives():
    from nexo.bridge.handlers.library_actions import _clean_preview

    preview = _clean_preview(
        {
            "name": "sample",
            "version": "1.0.0",
            "trust_level": "declarative",
            "tools": ["read_file"],
            "tags": ["pdf", "sk-1234567890abcdef token", "x" * 200],
        }
    )
    assert preview["tags"][0] == "pdf"
    assert "sk-1234567890abcdef" not in str(preview["tags"])
    assert "contenido truncado" in preview["tags"][2]
    assert len(preview["tags"][2]) <= 80 + len("\n[contenido truncado]")
