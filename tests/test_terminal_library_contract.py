"""S14: sondas del contrato previo a exponer confirmaciones en la TUI."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tests.test_bridge_library_actions import client  # noqa: F401 - fixture con motor y multiplexer reales


def test_prepare_exposes_all_permissions_that_commit_installs(client, tmp_path):  # noqa: F811
    """El humano debe poder revisar cada tool y su permiso antes del commit."""
    tools = [f"tool_{index:02d}" for index in range(31)]
    manifest: dict[str, Any] = {
        "id": "s14-preview-probe",
        "name": "Sonda S14",
        "version": "1.0.0",
        "api_version": "1",
        "description": "Paquete declarativo sintetico, sin ejecucion",
        "tools": tools,
        "tool_scopes": {tools[-1]: "network"},
    }
    archive = tmp_path / "s14-preview.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest))
        bundle.writestr("SKILL.md", "Texto inerte de prueba")
    event = client.call("library.action.prepare", action="install_skill", archive_path=str(archive))[-1]
    assert event["type"] == "library.action.result", event
    preview = event["result"]
    assert preview["status"] == "approval_required"
    assert preview["review"]["permissions"]["tool_scopes"] == {tools[-1]: "network"}
    assert preview["review"]["files"] == ["SKILL.md", "manifest.json"]
    assert preview["review"]["state_files"]
    committed = client.call(
        "library.action.commit",
        approval_id=preview["approval_id"],
        confirmation_token=preview["confirmation_token"],
        approved=True,
    )[-1]
    assert committed["type"] == "library.action.result", committed
    assert committed["result"]["status"] == "installed"
    installed = json.loads((tmp_path / "a" / "skills" / manifest["id"] / "manifest.json").read_text())
    assert installed["tools"] == tools
    assert installed["tool_scopes"] == {tools[-1]: "network"}
    assert preview["tools"] == tools, {
        "prepared_tool_count": len(preview["tools"]),
        "installed_tool_count": len(installed["tools"]),
        "unshown_tools": sorted(set(tools) - set(preview["tools"])),
        "prepared_tool_scopes": preview.get("tool_scopes"),
        "prepared_files": preview.get("files"),
    }


@pytest.mark.parametrize("change", ["registry", "target", "undeclared_file", "enablement"])
def test_changed_state_requires_new_preparation(client, tmp_path, change):
    from tests.test_skill_install_transaction import source_bundle

    archive = source_bundle(tmp_path, kind="zip", skill_id="s14-state")
    preview = client.call("library.action.prepare", action="install_skill", archive_path=str(archive))[-1]["result"]
    if change != "target":
        assert (
            client.call(
                "library.action.commit",
                approval_id=preview["approval_id"],
                confirmation_token=preview["confirmation_token"],
                approved=True,
            )[-1]["result"]["status"]
            == "installed"
        )
        preview = client.call("library.action.prepare", action="remove_skill", item_id="s14-state")[-1]["result"]
    target = tmp_path / "a" / "skills" / "s14-state"
    if change == "enablement":
        from nexo.skills import SkillStateStore

        SkillStateStore(tmp_path / "a").set_enabled("s14-state", True)
    elif change == "registry":
        path = Path(preview["review"]["state_files"][0])
        path.write_text(path.read_text() + "\n")
    elif change == "target":
        target.mkdir(parents=True)
        (target / "concurrent.txt").write_text("preserve")
    else:
        (target / "concurrent.txt").write_text("preserve")
    request = {
        "approval_id": preview["approval_id"],
        "confirmation_token": preview["confirmation_token"],
        "approved": True,
    }
    assert client.call("library.action.commit", **request)[-1]["type"] == "error"
    assert target.exists()
    assert client.call("library.action.commit", **request)[-1]["type"] == "error"


def test_client_cannot_mutate_the_stored_plan(client, tmp_path):
    from tests.test_skill_install_transaction import source_bundle

    archive = source_bundle(tmp_path, kind="zip", skill_id="s14-immutable")
    preview = client.call("library.action.prepare", action="install_skill", archive_path=str(archive))[-1]["result"]
    grant, token = preview["approval_id"], preview["confirmation_token"]
    preview["action"] = "remove_skill"
    preview["review"]["files"].clear()
    result = client.call("library.action.commit", approval_id=grant, confirmation_token=token, approved=True)[-1][
        "result"
    ]
    assert result["status"] == "installed"
    assert result["action"] == "install_skill"
    assert result["review"]["files"]


@pytest.mark.parametrize("bad", ["too_many_tools", "terminal_control"])
def test_unreviewable_package_is_rejected_without_installing(client, tmp_path, bad):
    manifest: dict[str, Any] = {
        "id": "s14-invalid",
        "name": "Sonda",
        "version": "1.0.0",
        "api_version": "1",
        "description": "Inerte",
    }
    if bad == "too_many_tools":
        manifest["tools"] = [f"tool_{i}" for i in range(513)]
    else:
        manifest["resources"] = ["hidden\x1b.txt"]
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest))
        bundle.writestr("SKILL.md", "Inerte")
        if bad == "terminal_control":
            bundle.writestr("hidden\x1b.txt", "Inerte")
    assert (
        client.call("library.action.prepare", action="install_skill", archive_path=str(archive))[-1]["type"] == "error"
    )
    assert not (tmp_path / "a" / "skills/s14-invalid").exists()
