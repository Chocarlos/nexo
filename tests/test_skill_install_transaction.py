from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from nexo.skills.installer import SkillInstaller
from nexo.skills.loader import discover_skills


def source_bundle(root: Path, *, kind: str, missing: str = "", skill_id: str = "transaction-test") -> Path:
    manifest = {
        "id": skill_id,
        "name": "Transaction test",
        "version": "1.0.0",
        "api_version": "1",
        "description": "Declarative fixture",
        "resources": ["resource.txt"],
    }
    files = {"manifest.json": json.dumps(manifest), "SKILL.md": "Instructions", "resource.txt": "Resource"}
    files.pop(missing, None)
    if kind == "zip":
        source = root / f"{skill_id}.zip"
        with zipfile.ZipFile(source, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
    else:
        source = root / f"{skill_id}-source"
        source.mkdir(exist_ok=True)
        for name, content in files.items():
            (source / name).write_text(content, encoding="utf-8")
    return source


@pytest.mark.parametrize("kind", ["zip", "directory"])
@pytest.mark.parametrize("missing", ["SKILL.md", "resource.txt"])
def test_invalid_skill_is_never_published_and_valid_retry_succeeds(tmp_path, kind, missing):
    installer = SkillInstaller(tmp_path)
    source = source_bundle(tmp_path, kind=kind, missing=missing)
    with pytest.raises((ValueError, KeyError)):
        installer.install(source)
    assert not (installer.root / "transaction-test").exists()
    assert not installer.state_path.exists()
    source_bundle(tmp_path, kind=kind)
    assert installer.install(source)["id"] == "transaction-test"


@pytest.mark.parametrize("kind", ["zip", "directory"])
def test_registration_error_rolls_back_only_new_skill_and_allows_retry(tmp_path, monkeypatch, kind):
    installer = SkillInstaller(tmp_path)
    installer.install(source_bundle(tmp_path, kind="zip", skill_id="existing-skill"))
    previous_state = installer.state_path.read_bytes()
    original_write = installer._write_state

    def disk_failure(values):
        raise OSError("synthetic disk failure")

    source = source_bundle(tmp_path, kind=kind)
    monkeypatch.setattr(installer, "_write_state", disk_failure)
    with pytest.raises(OSError, match="disk failure"):
        installer.install(source)
    assert not (installer.root / "transaction-test").exists()
    assert (installer.root / "existing-skill" / "SKILL.md").is_file()
    assert installer.state_path.read_bytes() == previous_state
    monkeypatch.setattr(installer, "_write_state", original_write)
    assert installer.install(source)["id"] == "transaction-test"


def test_staging_directory_is_not_a_discoverable_skill(tmp_path, monkeypatch):
    installer = SkillInstaller(tmp_path)
    original_extract = installer._extract

    def check_staging(*args, **kwargs):
        original_extract(*args, **kwargs)
        assert discover_skills(tmp_path, include_builtins=False).records == ()

    monkeypatch.setattr(installer, "_extract", check_staging)
    installer.install(source_bundle(tmp_path, kind="zip"))


def test_adapted_zip_registration_error_rolls_back(tmp_path, monkeypatch):
    installer = SkillInstaller(tmp_path)
    archive = tmp_path / "adapted.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "SKILL.md",
            "---\nname: adapted-skill\ndescription: Adaptada del mercado.\n---\ninstrucciones",
        )
        bundle.writestr("references/guide.md", "guia")

    def disk_failure(values):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(installer, "_write_state", disk_failure)
    with pytest.raises(OSError, match="disk failure"):
        installer.install(archive)
    assert not (installer.root / "adapted-skill").exists()
