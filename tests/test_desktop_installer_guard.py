"""Installer QA must not reuse a user's NSIS registration."""

from __future__ import annotations

import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import desktop_installer_registry as registry  # noqa: E402
import smoke_desktop_installer as installer  # noqa: E402
import smoke_desktop_upgrade as upgrade  # noqa: E402


@pytest.mark.parametrize("kind", ["installer", "upgrade"])
@pytest.mark.parametrize("failure", ["existing", "denied"])
def test_preflight_refuses_before_any_installer_or_temporary_profile(tmp_path, kind, failure):
    old, new = tmp_path / "old.exe", tmp_path / "new.exe"
    old.write_bytes(b"not executed")
    new.write_bytes(b"not executed")
    module = installer if kind == "installer" else upgrade
    reader = "product_installations" if kind == "installer" else "_uninstall_registry_display_names"
    reading = (
        {"return_value": {"Nexo Desktop 0.1.0"}}
        if failure == "existing"
        else {"side_effect": PermissionError("registry denied")}
    )
    expected = module.SmokeError if failure == "existing" else PermissionError
    with (
        mock.patch.object(module, reader, **reading),
        mock.patch.object(module, "_run") as run,
        mock.patch.object(module.tempfile, "mkdtemp") as temporary,
        pytest.raises(expected),
    ):
        if kind == "installer":
            installer._run_smoke(old, launch_seconds=1, install_timeout=1, uninstall_timeout=1)
        else:
            upgrade.run_smoke(
                old,
                new,
                old_version="0.1.0",
                new_version="0.2.0",
                launch_timeout=1,
                install_timeout=1,
                uninstall_timeout=1,
            )
    run.assert_not_called()
    temporary.assert_not_called()


def test_registry_read_failure_is_not_treated_as_absence(monkeypatch):
    monkeypatch.setattr(registry, "sys", SimpleNamespace(platform="win32"))
    denied = SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=mock.Mock(side_effect=PermissionError("denied")))
    monkeypatch.setitem(sys.modules, "winreg", denied)
    with pytest.raises(PermissionError):
        registry.product_installations()


def test_missing_uninstall_root_is_an_empty_snapshot(monkeypatch):
    monkeypatch.setattr(registry, "sys", SimpleNamespace(platform="win32"))
    missing = SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=mock.Mock(side_effect=FileNotFoundError()))
    monkeypatch.setitem(sys.modules, "winreg", missing)
    assert registry.product_installations() == set()


def test_registry_snapshot_filters_product_and_reads_until_real_end(monkeypatch):
    monkeypatch.setattr(registry, "sys", SimpleNamespace(platform="win32"))
    ended = OSError("end")
    ended.winerror = 259
    fake = SimpleNamespace(
        HKEY_CURRENT_USER=1,
        OpenKey=lambda parent, name: nullcontext("root" if name.startswith("Software") else name),
        EnumKey=mock.Mock(side_effect=["other", "nexo", ended]),
        QueryValueEx=lambda handle, name: ("Nexo Desktop 0.1.0" if handle == "nexo" else "Other App", 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    assert registry.product_installations() == {"Nexo Desktop 0.1.0"}
