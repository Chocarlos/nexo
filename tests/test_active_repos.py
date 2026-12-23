"""Tests para nexo/active_repos.py."""

import json
from pathlib import Path

from nexo.active_repos import ActiveRepoRegistry
from nexo.licensing import LicenseGate, LicenseService


def _mock_gate(limit: int | None, monkeypatch) -> LicenseGate:
    """Mockea un gate que devuelve limit para max_active_repositories."""
    from nexo.licensing import Entitlements, LicenseSnapshot

    class _MockService(LicenseService):
        def status(self) -> LicenseSnapshot:
            limits = {"max_active_repositories": limit} if limit is not None else {}
            return LicenseSnapshot(
                license_type="license",
                edition="enterprise",
                effective_edition="enterprise",
                entitlements=Entitlements(edition="enterprise", limits=limits, source="file"),
                status="valid",
                source="file",
            )

    service = _MockService()
    gate = LicenseGate(service=service)
    from nexo.licensing import LICENSE_ENFORCEMENT_ENV

    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "1")
    return gate


def test_active_repos_registry_creation(tmp_path: Path, monkeypatch) -> None:
    registry_path = tmp_path / "active_repos.json"
    gate = _mock_gate(limit=1, monkeypatch=monkeypatch)
    registry = ActiveRepoRegistry(registry_path, license_gate=gate)
    assert registry.active_repos() == []


def test_active_repos_register_success(tmp_path: Path, monkeypatch) -> None:
    registry_path = tmp_path / "active_repos.json"
    gate = _mock_gate(limit=2, monkeypatch=monkeypatch)
    registry = ActiveRepoRegistry(registry_path, license_gate=gate)

    ok, msg = registry.register(tmp_path / "repo1")
    assert ok
    assert len(registry.active_repos()) == 1

    ok, msg = registry.register(tmp_path / "repo1")
    assert ok
    assert "ya esta" in msg
    assert len(registry.active_repos()) == 1


def test_active_repos_register_limit_reached(tmp_path: Path, monkeypatch) -> None:
    registry_path = tmp_path / "active_repos.json"
    gate = _mock_gate(limit=1, monkeypatch=monkeypatch)
    registry = ActiveRepoRegistry(registry_path, license_gate=gate)

    ok, msg = registry.register(tmp_path / "repo1")
    assert ok

    ok, msg = registry.register(tmp_path / "repo2")
    assert not ok
    assert "Limite" in msg
    assert len(registry.active_repos()) == 1


def test_active_repos_no_limit(tmp_path: Path, monkeypatch) -> None:
    registry_path = tmp_path / "active_repos.json"
    gate = _mock_gate(limit=-1, monkeypatch=monkeypatch)
    registry = ActiveRepoRegistry(registry_path, license_gate=gate)

    for i in range(10):
        ok, _ = registry.register(tmp_path / f"repo{i}")
        assert ok
    assert len(registry.active_repos()) == 10


def test_active_repos_corruption_fails_closed_once_then_recovers(tmp_path: Path, monkeypatch) -> None:
    registry_path = tmp_path / "active_repos.json"
    registry_path.write_text("not json")

    gate = _mock_gate(limit=1, monkeypatch=monkeypatch)
    registry = ActiveRepoRegistry(registry_path, license_gate=gate)

    assert registry.active_repos() == []

    # NEXO-2a4.23: con limite aplicable la corrupcion falla cerrado y el original se conserva.
    ok, _ = registry.register(tmp_path / "repo1")
    assert not ok
    assert (tmp_path / "active_repos.json.corrupt").read_text() == "not json"
    ok, _ = registry.register(tmp_path / "repo1")
    assert ok
    assert len(registry.active_repos()) == 1

    # Escribimos JSON invalido en semantica
    registry_path.write_text(json.dumps({"repos": "no es lista"}))
    assert registry.active_repos() == []


def test_active_repos_symlinks(tmp_path: Path, monkeypatch) -> None:
    registry_path = tmp_path / "active_repos.json"
    gate = _mock_gate(limit=1, monkeypatch=monkeypatch)
    registry = ActiveRepoRegistry(registry_path, license_gate=gate)

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    symlink_dir = tmp_path / "symlink_dir"
    try:
        import os

        os.symlink(real_dir, symlink_dir)
    except OSError:
        # En Windows puede fallar sin permisos, saltear test
        return

    ok, _ = registry.register(real_dir)
    assert ok

    # Symlink se resuelve al original, por lo que ya esta registrado
    ok, msg = registry.register(symlink_dir)
    assert ok
    assert "ya esta" in msg
    assert len(registry.active_repos()) == 1


def _unwritable_registry(tmp_path: Path) -> ActiveRepoRegistry:
    blocker = tmp_path / "bloqueo"
    blocker.write_text("no es un directorio", encoding="utf-8")  # mkdir del padre falla con OSError
    return ActiveRepoRegistry(blocker / "active_repos.json", license_gate=LicenseGate())


def test_register_reports_failure_when_registry_cannot_be_written(tmp_path: Path) -> None:
    registry = _unwritable_registry(tmp_path)
    ok, msg = registry.register(tmp_path / "repo")
    assert ok is False
    assert "No se pudo guardar" in msg and "exito" not in msg
    assert registry.active_repos() == []


def test_write_document_raises_typed_error(tmp_path: Path) -> None:
    import pytest

    from nexo.active_repos import ActiveRepoWriteError

    with pytest.raises(ActiveRepoWriteError):
        _unwritable_registry(tmp_path)._write_document({"repos": []})


def test_cli_repos_register_exits_nonzero_on_write_failure(tmp_path: Path, monkeypatch, capsys) -> None:
    import pytest

    from nexo import active_repos, cli

    registry = _unwritable_registry(tmp_path)
    monkeypatch.setattr(active_repos, "default_active_repo_registry", lambda: registry)
    with pytest.raises(SystemExit) as raised:
        cli.main(["repos", "register", str(tmp_path / "repo")])
    out = capsys.readouterr().out
    assert raised.value.code == 1
    assert "No se pudo guardar" in out and "registrado con exito" not in out
