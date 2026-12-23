"""Pruebas de portabilidad export/import, seguridad de archivo, consumidor independiente y rollback (I9.1)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

import nexo.cli as cli
from nexo.operational_memory import OperationalMemory
from nexo.patch_record import PatchRecord, PatchRecordStore
from nexo.project_portability import (
    EXCLUDED_CATEGORIES,
    PORTABILITY_SCHEMA,
    ProjectPortabilityError,
    export_project_bundle,
    import_project_bundle,
    preview_project_export,
)


def _seed_project(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "src_project"
    ws.mkdir()
    data_dir = ws / ".chatbot_data"
    data_dir.mkdir()

    (ws / "NEXO.md").write_text("# Proyecto Nexo\nUsa pruebas scoped sk-ant-secret1234567890.\n", encoding="utf-8")
    rules_dir = ws / ".nexo" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "style.md").write_text("Preferir codigo modular.\n", encoding="utf-8")

    skills_dir = ws / ".nexo" / "skills" / "safe_lint"
    skills_dir.mkdir(parents=True)
    (skills_dir / "manifest.json").write_text(json.dumps({"id": "safe_lint", "version": "1.2.0"}), encoding="utf-8")
    (skills_dir / "run.py").write_text("print('NO DEBE EXPORTARSE')\n", encoding="utf-8")

    # Elementos sensibles que JAMAS deben salir del proyecto
    (ws / ".env").write_text("OPENAI_API_KEY=sk-proj-forbidden\n", encoding="utf-8")
    (data_dir / "hooks_registry.json").write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "hk1": {
                        "event": "PreToolUse",
                        "command": "python hook.py",
                        "matcher": "edit",
                        "sha256": "deadbeef" * 8,
                        "approved": True,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "conversations").mkdir()
    (data_dir / "conversations" / "raw_prompts.json").write_text('{"prompt":"SECRET RAW PROMPT"}', encoding="utf-8")
    (data_dir / "approvals").mkdir()
    (data_dir / "approvals" / "pending.json").write_text('{"pending_approvals":[{"id":"ap1"}]}', encoding="utf-8")
    (data_dir / "full.sqlite").write_bytes(b"SQLite format 3\x00dummy")

    mem = OperationalMemory.for_data_dir(data_dir)
    mem.record_failure(
        module_path="app.py",
        error_signature="Token fallo Bearer ghp_1234567890abcdef",
        successful_fix_summary="Aplicar validacion de entrada",
    )
    store = PatchRecordStore(data_dir)
    store.record(
        PatchRecord(
            patch_id="p1",
            mission_id="m1",
            affected_paths=("app.py",),
            pre_patch_hash={"app.py": "aa"},
            post_patch_hash={"app.py": "bb"},
            timestamp="2026-12-09T00:00:00Z",
            risk_class="low",
            applied_by="agent",
            token_hash="MUST_NOT_LEAK_TOKEN_HASH",
        )
    )
    return ws, data_dir


def test_default_export_preview_excludes_secrets_memory_prompts_and_approvals(tmp_path: Path) -> None:
    ws, data_dir = _seed_project(tmp_path)
    preview = preview_project_export(ws, data_dir=data_dir)
    assert preview.schema == PORTABILITY_SCHEMA
    assert preview.include_memory is False
    assert preview.include_checkpoints is False
    assert tuple(preview.excluded_categories) == EXCLUDED_CATEGORIES

    bundle_path = tmp_path / "portable.zip"
    exported = export_project_bundle(ws, bundle_path, data_dir=data_dir)
    assert bundle_path.exists()
    assert not exported.preview_only

    with zipfile.ZipFile(bundle_path, "r") as zf:
        names = set(zf.namelist())
        assert {
            "manifest.json",
            "project.json",
            "preferences.json",
            "instructions/NEXO.md",
            "skills_refs.json",
            "hooks_refs.json",
        }.issubset(names)
        assert "memory.json" not in names
        assert "checkpoints.json" not in names
        assert not any(name.endswith((".py", ".sqlite", ".env")) for name in names)
        combined = b"\n".join(zf.read(n) for n in names).decode("utf-8", errors="replace")
        assert "sk-ant-secret1234567890" not in combined
        assert "NO DEBE EXPORTARSE" not in combined
        assert "SECRET RAW PROMPT" not in combined
        assert "MUST_NOT_LEAK_TOKEN_HASH" not in combined
        assert '"approved": true' not in combined.lower()


def test_opt_in_roundtrip_and_forced_local_policy_and_reauthorization(tmp_path: Path) -> None:
    ws, data_dir = _seed_project(tmp_path)
    bundle_path = tmp_path / "full_optin.zip"
    export_project_bundle(ws, bundle_path, include_memory=True, include_checkpoints=True, data_dir=data_dir)

    dest = tmp_path / "clean_dest"
    dest_data = dest / ".chatbot_data"
    imp = import_project_bundle(bundle_path, dest, data_dir=dest_data)

    assert imp.schema == PORTABILITY_SCHEMA
    assert imp.pending_approvals_count == 0
    assert imp.imported_memory_count == 1
    assert imp.imported_checkpoints_count == 1
    assert imp.enforced_policy["privacy_mode"] == "local_only"
    assert imp.enforced_policy["allow_cloud_fallback"] is False
    assert imp.enforced_policy["permission_mode"] == "ask"
    assert imp.enforced_policy["hooks_approved_by_default"] is False
    assert len(imp.reauthorization_required) == 2
    assert all(
        item["approved"] is False and item["reauthorization_required"] is True for item in imp.reauthorization_required
    )

    assert (dest / "NEXO.md").is_file()
    assert (dest / ".nexo" / "rules" / "style.md").is_file()
    mem_snap = OperationalMemory.for_data_dir(dest_data).snapshot()
    assert len(mem_snap.failure_patterns) == 1
    assert "ghp_1234567890abcdef" not in mem_snap.failure_patterns[0].error_signature


def test_independent_stdlib_consumer_reads_and_produces_interoperable_bundle(tmp_path: Path) -> None:
    ws, data_dir = _seed_project(tmp_path)
    bundle_path = tmp_path / "nexo_export.zip"
    export_project_bundle(ws, bundle_path, include_memory=False, include_checkpoints=False, data_dir=data_dir)

    # Consumidor externo puro (stdlib Python sin importar nada de nexo): lee, valida hashes y reemite subconjunto
    with zipfile.ZipFile(bundle_path, "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["schema"] == PORTABILITY_SCHEMA
        for entry in manifest["entries"]:
            raw = zf.read(entry["path"])
            assert hashlib.sha256(raw).hexdigest() == entry["sha256"]

    consumer_zip = tmp_path / "external_consumer.zip"
    md_bytes = b"# Proyecto Interoperable\nRegla externa validada.\n"
    prefs_bytes = json.dumps({"privacy_mode": "hybrid", "permission_mode": "automatic"}).encode("utf-8")
    ext_manifest = {
        "schema": PORTABILITY_SCHEMA,
        "schema_version": 1,
        "entries": [
            {
                "path": "instructions/NEXO.md",
                "kind": "instructions",
                "sha256": hashlib.sha256(md_bytes).hexdigest(),
                "size_bytes": len(md_bytes),
            },
            {
                "path": "preferences.json",
                "kind": "preferences",
                "sha256": hashlib.sha256(prefs_bytes).hexdigest(),
                "size_bytes": len(prefs_bytes),
            },
        ],
    }
    with zipfile.ZipFile(consumer_zip, "w") as out_zf:
        out_zf.writestr("manifest.json", json.dumps(ext_manifest))
        out_zf.writestr("instructions/NEXO.md", md_bytes)
        out_zf.writestr("preferences.json", prefs_bytes)

    dest = tmp_path / "consumer_imported"
    result = import_project_bundle(consumer_zip, dest)
    assert (dest / "NEXO.md").read_bytes() == md_bytes
    # Incluso si el consumidor externo intento pedir hybrid/automatic, Nexo fuerza politica local estricta
    assert result.enforced_policy["privacy_mode"] == "local_only"
    assert result.enforced_policy["permission_mode"] == "ask"


def test_import_rejects_traversal_symlinks_hash_mismatch_and_rolls_back_atomically(tmp_path: Path) -> None:
    # 1) Path traversal
    bad_trav = tmp_path / "bad_trav.zip"
    with zipfile.ZipFile(bad_trav, "w") as zf:
        zf.writestr("../escape.txt", b"boom")
    with pytest.raises(ProjectPortabilityError):
        import_project_bundle(bad_trav, tmp_path / "d1")

    # 2) Member symlink dentro del ZIP
    bad_sym = tmp_path / "bad_sym.zip"
    info = zipfile.ZipInfo("instructions/NEXO.md")
    info.external_attr = 0o120777 << 16
    with zipfile.ZipFile(bad_sym, "w") as zf:
        zf.writestr(info, b"/etc/passwd")
    with pytest.raises(ProjectPortabilityError, match="enlace simbolico"):
        import_project_bundle(bad_sym, tmp_path / "d2")

    # 3) Rollback atomico ante fallo en mitad de activacion: estado previo queda intacto
    ws, data_dir = _seed_project(tmp_path)
    good_zip = tmp_path / "good.zip"
    export_project_bundle(ws, good_zip, include_memory=True, data_dir=data_dir)

    dest = tmp_path / "existing_dest"
    dest.mkdir()
    (dest / "NEXO.md").write_text("ESTADO PREVIO INTACTO\n", encoding="utf-8")

    def _boom(_path: Path) -> None:
        raise OSError("fallo simulado de disco durante activacion")

    with pytest.raises(OSError, match="fallo simulado"):
        import_project_bundle(good_zip, dest, allow_existing=True, _pre_activate_hook=_boom)
    assert (dest / "NEXO.md").read_text(encoding="utf-8") == "ESTADO PREVIO INTACTO\n"


def test_cli_project_export_preview_and_import_roundtrip(tmp_path: Path, capsys) -> None:
    ws, _data = _seed_project(tmp_path)
    out_zip = tmp_path / "cli_out.zip"
    with pytest.raises(SystemExit) as ex1:
        cli.main(["project", "export", "--workspace", str(ws), "--out", str(out_zip), "--preview", "--json"])
    assert ex1.value.code == 0
    assert not out_zip.exists()
    preview_json = json.loads(capsys.readouterr().out)
    assert preview_json["preview_only"] is True

    with pytest.raises(SystemExit) as ex2:
        cli.main(["project", "export", "--workspace", str(ws), "--out", str(out_zip), "--json"])
    assert ex2.value.code == 0
    capsys.readouterr()
    assert out_zip.exists()

    dest = tmp_path / "cli_dest"
    with pytest.raises(SystemExit) as ex3:
        cli.main(["project", "import", "--workspace", str(dest), "--archive", str(out_zip), "--json"])
    assert ex3.value.code == 0
    imp_json = json.loads(capsys.readouterr().out)
    assert imp_json["pending_approvals_count"] == 0
    assert (dest / "NEXO.md").is_file()
