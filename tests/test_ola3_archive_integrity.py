"""A10: los tres instaladores consumen exactamente el ZIP cuyo hash comprobaron."""

import hashlib
import json
import zipfile

import pytest

from nexo import __version__
from nexo.archive_snapshot import archive_snapshot
from nexo.extras import ExtraManager
from nexo.skills.installer import SkillInstaller
from nexo.updater import ReleaseUpdater


def test_private_snapshot_is_closed_on_consumer_failure(tmp_path):
    archive = tmp_path / "large.zip"
    data = b"verified bytes" * (9 * 1024 * 1024 // 14)
    archive.write_bytes(data)
    with pytest.raises(ValueError, match="consumer"):
        with archive_snapshot(archive) as (snapshot, digest):
            assert snapshot.read() == data
            assert digest == hashlib.sha256(data).hexdigest()
            archive.write_bytes(b"replaced")
            snapshot.seek(0)
            assert snapshot.read() == data
            raise ValueError("consumer")
    assert snapshot.closed


@pytest.mark.parametrize("surface", ["updater", "extra", "skill"])
def test_swap_after_hash_cannot_install_unverified_bytes(tmp_path, monkeypatch, surface):
    original_zip = zipfile.ZipFile
    archive = tmp_path / "bundle.zip"
    malicious = tmp_path / "replacement.zip"
    if surface == "skill":
        metadata = {
            "id": "sample-skill",
            "name": "Sample",
            "version": "1.0.0",
            "api_version": "1",
            "description": "test",
            "instructions": "SKILL.md",
            "tools": ["read_file"],
            "resources": [],
            "allowed_modes": ["ANY"],
            "output_contract": "report",
            "trust_level": "declarative",
        }
        member = "SKILL.md"
    else:
        metadata = {"id": "demo", "version": "1.0.0", "core_version": __version__, "description": "test"}
        member = "payload/app.txt"
    for path, content in ((archive, "verified"), (malicious, "UNVERIFIED")):
        with original_zip(path, "w") as bundle:
            if surface != "updater":
                bundle.writestr("manifest.json", json.dumps(metadata))
            bundle.writestr(member, content)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    manifest = tmp_path / "release.json"
    manifest.write_text(
        json.dumps(
            {
                "product": "nexo-agent",
                "version": "1.1.0",
                "channel": "experimental",
                "archive_sha256": digest,
                "platforms": ["any"],
                "architectures": ["any"],
                "signed": False,
            }
        )
    )
    swapped = False

    def swap_then_open(source, *args, **kwargs):
        nonlocal swapped
        if not swapped:
            swapped = True
            archive.write_bytes(malicious.read_bytes())
        return original_zip(source, *args, **kwargs)

    monkeypatch.setattr(zipfile, "ZipFile", swap_then_open)
    if surface == "updater":
        install = tmp_path / "app"
        ReleaseUpdater(install, current_version="1.0.0").apply(archive, manifest, allow_unsigned_experimental=True)
        output = install / "app.txt"
    elif surface == "extra":
        record = ExtraManager(tmp_path).install(archive, expected_sha256=digest)
        assert record.archive_sha256 == digest
        output = record.root / member
    else:
        installer = SkillInstaller(tmp_path)
        installer.install(archive, expected_sha256=digest)
        output = installer.root / "sample-skill" / member
    assert swapped
    assert output.read_text() == "verified"
