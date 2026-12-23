from __future__ import annotations

import zipfile

import pytest

from nexo.bridge.handlers.library_actions_packages import validate_plugin
from nexo.plugin_catalog import discover_plugin_catalog
from nexo.plugin_loader import PluginLoader
from nexo.plugin_packages import PluginPackages
from tests.test_bridge_library_actions import _result, client  # noqa: F401 - fixture compartida real


def _zip(tmp_path):
    marker = tmp_path / "executed.txt"
    code = f"""from pathlib import Path
from nexo.commands.base import CommandPlugin, CommandResult
MANIFEST = {{'name':'local-demo','version':'1.0.0','author':'test','description':'local', 'commands':['/local-demo']}}
Path({str(marker)!r}).write_text('executed')
class LocalDemo(CommandPlugin):
    def handle(self, user_input, context):
        return CommandResult(handled=False)
"""
    archive = tmp_path / "plugin.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("demo.py", code)
    return archive, marker


def _commit(client, preview, approved=True):
    return _result(
        client.call(
            "library.action.commit",
            approval_id=preview["approval_id"],
            confirmation_token=preview["confirmation_token"],
            approved=approved,
        )
    )


def test_install_disable_activation_digest_and_removal_via_real_bridge(client, tmp_path):
    archive, marker = _zip(tmp_path)
    preview = _result(client.call("library.action.prepare", action="install_plugin", archive_path=str(archive)))
    assert preview["tools"] == ["/local-demo"] and not marker.exists()
    assert _commit(client, preview)["status"] == "installed"
    root = tmp_path / "a"
    manager = PluginPackages(root)
    assert not manager.entries()["local-demo"]["enabled"] and not marker.exists()
    assert len(PluginLoader(root).load().plugins) == 1
    entry = next(e for e in discover_plugin_catalog(root)["entries"] if e["source"] == "managed")
    assert entry["status"] == "disabled" and not marker.exists()
    enable = _result(client.call("library.action.prepare", action="enable_plugin", item_id="local-demo"))
    assert _commit(client, enable, False)["status"] == "cancelled"
    assert len(PluginLoader(root).load().plugins) == 1 and not marker.exists()
    enable = _result(client.call("library.action.prepare", action="enable_plugin", item_id="local-demo"))
    assert _commit(client, enable)["status"] == "enabled"
    assert not marker.exists()  # confirmar tampoco importa; el proximo arranque lo hace
    loaded = PluginLoader(root).load()
    assert not loaded.errors and len(loaded.plugins) == 2 and marker.exists()
    marker.unlink()
    path = manager.target("local-demo")
    path.write_text(path.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    assert PluginLoader(root).load().quarantined and not marker.exists()
    enable = _result(client.call("library.action.prepare", action="enable_plugin", item_id="local-demo"))
    path.write_text(path.read_text(encoding="utf-8") + "\n# drift2\n", encoding="utf-8")
    assert (
        client.call(
            "library.action.commit",
            approval_id=enable["approval_id"],
            confirmation_token=enable["confirmation_token"],
            approved=True,
        )[-1]["type"]
        == "error"
    )
    removal = _result(client.call("library.action.prepare", action="remove_plugin", item_id="local-demo"))
    assert _commit(client, removal)["status"] == "removed" and not path.exists()


@pytest.mark.parametrize("bad", ["../demo.py", "folder/demo.py", "DEMO.PY", "manifest.json"])
def test_untrusted_archive_layout_is_not_executed(tmp_path, bad):
    archive, marker = _zip(tmp_path)
    with zipfile.ZipFile(archive, "a") as bundle:
        bundle.writestr(bad, "raise AssertionError('must not execute')")
    with pytest.raises(ValueError):
        PluginPackages(tmp_path).preview(archive, validate_plugin)
    assert not marker.exists()


def test_disabled_managed_plugin_cannot_be_loaded_through_explicit_spec(client, tmp_path):
    archive, marker = _zip(tmp_path)
    preview = _result(client.call("library.action.prepare", action="install_plugin", archive_path=str(archive)))
    _commit(client, preview)
    target = PluginPackages(tmp_path / "a").target("local-demo")
    result = PluginLoader(tmp_path / "a", explicit_specs=(str(target),)).load()
    assert result.quarantined and not marker.exists()
