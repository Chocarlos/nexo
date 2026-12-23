from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import socket
import ssl
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo import __version__
from nexo.agent_runtime import AgentRuntime
from nexo.archive_paths import ZipExtractionLimits, copy_zip_member_bounded
from nexo.bridge.handlers.library_actions_packages import preview_archive, validate_plugin
from nexo.bridge.managed_runtime_updates import MARKER as RUNTIME_MARKER
from nexo.bridge.managed_runtime_updates import apply_package, inbox, package_paths
from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.event_bus import EventBus
from nexo.extras import ExtraManager
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.git_workflow import GitRemoteError, _github_headers, _urllib_json_request
from nexo.http_contracts import RATE_LIMIT_MAX_REQUESTS
from nexo.operational_memory import OperationalMemory
from nexo.plugin_packages import PluginPackages
from nexo.project_context import ProjectContextManager
from nexo.risk_policy import ProjectRiskPolicy  # noqa: F401
from nexo.shell_runner import PendingAction, SafeShellRunner, scrubbed_subprocess_env
from nexo.shell_runner_helpers import is_secret_env_entry, is_secret_env_key
from nexo.skills.installer import SkillInstaller
from nexo.updater import ReleaseUpdater
from nexo.web_tools import _SameOriginRedirectHandler, _urllib_fetch
from tests.http_test_utils import start_loopback_server


def _forge_zip_sizes(
    raw: bytes, member_name: str, *, fake_file_size: int, fake_compress_size: int | None = None
) -> bytes:
    """Falsifica el tamano declarado en local header y central directory sin alterar el stream comprimido."""
    data = bytearray(raw)
    encoded_name = member_name.encode("utf-8")
    local_sig = b"PK\x03\x04"
    cd_sig = b"PK\x01\x02"

    pos = 0
    while True:
        idx = data.find(local_sig, pos)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", data, idx + 26)[0]
        name_bytes = bytes(data[idx + 30 : idx + 30 + name_len])
        if name_bytes == encoded_name:
            if fake_compress_size is not None:
                struct.pack_into("<I", data, idx + 18, fake_compress_size)
            struct.pack_into("<I", data, idx + 22, fake_file_size)
            break
        pos = idx + 4

    pos = 0
    while True:
        idx = data.find(cd_sig, pos)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", data, idx + 28)[0]
        name_bytes = bytes(data[idx + 46 : idx + 46 + name_len])
        if name_bytes == encoded_name:
            if fake_compress_size is not None:
                struct.pack_into("<I", data, idx + 20, fake_compress_size)
            struct.pack_into("<I", data, idx + 24, fake_file_size)
            break
        pos = idx + 4
    return bytes(data)


def _write_release_manifest(path: Path, archive: Path, *, version: str = "1.1.0") -> Path:
    path.write_text(
        json.dumps(
            {
                "product": "nexo-agent",
                "version": version,
                "channel": "experimental",
                "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                "platforms": ["any"],
                "architectures": ["any"],
                "signed": False,
            }
        ),
        encoding="utf-8",
    )
    return path


class _FakeSocket:
    def __init__(self, chunks: list[bytes], records: dict[str, object]) -> None:
        self._chunks = list(chunks)
        self._records = records
        self._sent: list[bytes] = []
        self.timeout: float | None = None
        self.closed = False

    def settimeout(self, value: float | None) -> None:
        self.timeout = value

    def connect(self, sockaddr: object) -> None:
        cast_conns = self._records.setdefault("connects", [])
        assert isinstance(cast_conns, list)
        cast_conns.append(sockaddr)

    def sendall(self, data: bytes) -> None:
        self._sent.append(data)
        sent = self._records.setdefault("sent", [])
        assert isinstance(sent, list)
        sent.append(data)

    def makefile(self, mode: str = "r", buffering: int = -1):  # noqa: ANN201
        del mode, buffering
        payload = self._chunks.pop(0) if self._chunks else b""
        return io.BytesIO(payload)

    def close(self) -> None:
        self.closed = True


class T22SecretEnvScrubTests(unittest.TestCase):
    _MARKERS = ("TOKEN", "SECRET", "KEY", "PASSWORD", "PASSWD", "CREDENTIAL", "API", "AUTH", "PRIVATE")

    def test_detects_secret_keys_and_value_patterns_without_breaking_legacy_key_helper(self) -> None:
        self.assertTrue(is_secret_env_key("OPENAI_API_KEY", self._MARKERS))
        self.assertFalse(is_secret_env_key("DATABASE_URL", self._MARKERS))

        for key in (
            "DATABASE_URL",
            "database_url",
            "REDIS_URL",
            "POSTGRES_URL",
            "MONGODB_URI",
            "AMQP_URL",
            "GITHUB_PAT",
            "SENTRY_DSN",
            "REPLICA_URI",
            "SESSION_COOKIE",
            "USER_SESSION",
            "SERVICE_BEARER",
            "NOTIFY_WEBHOOK",
            "SQL_CONNSTR",
        ):
            with self.subTest(key=key):
                self.assertTrue(is_secret_env_entry(key, "valor-cualquiera", self._MARKERS))

        for value in (
            "postgres://app:hunter2@db.internal:5432/nexo",
            "redis://:secret@cache.internal:6379/0",
            "https://alice:s3cr3t@api.example.com/resource",
            "ghp_0123456789abcdefABCD",
            "github_pat_11AAAAAA_0123456789abcdef",
            "glpat-0123456789abcdef",
            "sk-proj-0123456789abcdef",
            '"sk-quoted-secret"',
            "xoxb-1234567890-abcdef",
            "AIzaSyDummyKeyForTest12345",
        ):
            with self.subTest(value=value):
                self.assertTrue(is_secret_env_entry("CUSTOM_VAR", value, self._MARKERS))

    def test_legitimate_values_do_not_false_positive(self) -> None:
        legit = (
            ("PATH", r"C:\Python312\Scripts;C:\Users\dev\sk-tools\bin"),
            ("PATHEXT", ".COM;.EXE;.BAT"),
            ("HOMEPATH", r"\Users\carlos"),
            ("PYTHONPATH", r"C:\repo\src"),
            ("DOCS_URL", "https://docs.python.org/3/library/urllib.html"),
            ("HANDLE_URL", "https://example.com/@usuario/perfil"),
            ("SSH_REMOTE", "ssh://git@github.com/org/repo.git"),
            ("OLLAMA_HOST", "http://127.0.0.1:11434"),
            ("TASK_NOTE", "ejecuta task-runner y revisa sk- en medio de una frase"),
            ("DESK_LABEL", "my-desk-config"),
        )
        for key, value in legit:
            with self.subTest(key=key, value=value):
                self.assertFalse(is_secret_env_entry(key, value, self._MARKERS))

    def test_scrubbed_and_minimal_envs_strip_secrets_from_real_command_callers(self) -> None:
        fake_env = {
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "USERPROFILE": os.environ.get("USERPROFILE", ""),
            "HOME": os.environ.get("HOME", ""),
            "OLLAMA_HOST": "http://127.0.0.1:11434",
            "DATABASE_URL": "postgres://user:pass@db.local/prod",
            "REDIS_URL": "redis://cache.local:6379/0",
            "GITHUB_PAT": "ghp_secretvalue1234567890",
            "UNMARKED_URI": "amqp://user:secret@mq.internal:5672/",
            "UNMARKED_PREFIX": "glpat-abcdef123456",
            "SAFE_URL": "https://docs.python.org/3/",
            "SAFE_TEXT": "texto con sk- en el medio",
        }
        with patch.dict(os.environ, fake_env, clear=True):
            scrubbed = scrubbed_subprocess_env({"EXTRA_SK": "sk-injected", "EXTRA_SAFE": "ok"})
            for hidden in ("DATABASE_URL", "REDIS_URL", "GITHUB_PAT", "UNMARKED_URI", "UNMARKED_PREFIX", "EXTRA_SK"):
                self.assertNotIn(hidden, scrubbed)
            self.assertEqual(scrubbed["SAFE_URL"], "https://docs.python.org/3/")
            self.assertEqual(scrubbed["SAFE_TEXT"], "texto con sk- en el medio")
            self.assertEqual(scrubbed["EXTRA_SAFE"], "ok")

            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                runner = SafeShellRunner(root, 10)
                action = PendingAction(
                    description="check",
                    argv=[sys.executable, "--version"],
                    cwd=str(root),
                    origin="agent",
                    env={"POSTGRES_URL": "postgres://u:p@h/db", "SAFE_FLAG": "1"},
                )
                resolved_env = runner._resolve_subprocess_env(action)
                assert resolved_env is not None
                self.assertNotIn("POSTGRES_URL", resolved_env)
                self.assertNotIn("DATABASE_URL", resolved_env)
                self.assertEqual(resolved_env["SAFE_FLAG"], "1")

                (root / ".git").mkdir()
                data_dir = root / ".chatbot_data"
                scope_store = ConversationScopeStore(data_dir)
                scope = (
                    scope_store.create("sec-debts")
                    .open_as_project(root, data_root=data_dir)
                    .with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
                )
                svc = RunCommandService(
                    FilesystemScopeResolver(ProjectContextManager(root, ".chatbot_data"), scope),
                )
                script = (
                    "import json, os; "
                    "print(json.dumps({k: k in os.environ for k in "
                    "['DATABASE_URL','REDIS_URL','GITHUB_PAT','UNMARKED_URI','UNMARKED_PREFIX','SAFE_URL','SAFE_TEXT','PATH']}))"
                )
                res = svc.run_command([sys.executable, "-c", script], cwd=str(root), approved=True)
                self.assertEqual(res.status, "ok", res.output)
                seen = json.loads(res.output.strip())
                self.assertFalse(seen["DATABASE_URL"])
                self.assertFalse(seen["REDIS_URL"])
                self.assertFalse(seen["GITHUB_PAT"])
                self.assertFalse(seen["UNMARKED_URI"])
                self.assertFalse(seen["UNMARKED_PREFIX"])
                self.assertTrue(seen["SAFE_URL"])
                self.assertTrue(seen["SAFE_TEXT"])
                self.assertTrue(seen["PATH"])


class T23ZipBombGuardTests(unittest.TestCase):
    @staticmethod
    def _patch_zip_info_sizes(
        bundle: zipfile.ZipFile, member: str, *, file_size: int, compress_size: int | None = None
    ) -> None:
        info = bundle.getinfo(member)
        info.file_size = file_size
        if compress_size is not None:
            info.compress_size = compress_size

    def test_copy_zip_member_bounded_stops_forged_header_with_real_64k_accounting(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("payload/bomb.txt", b"A" * (256 * 1024))
        raw = buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "bomb.txt"
            limits = ZipExtractionLimits(
                max_members=10, max_member_bytes=1024 * 1024, max_total_bytes=1024 * 1024, max_ratio=100
            )
            with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
                real_info = bundle.getinfo("payload/bomb.txt")
                lying_info = zipfile.ZipInfo(real_info.filename)
                lying_info.file_size = 10
                lying_info.compress_size = 999_999_999
                self.assertEqual(lying_info.file_size, 10)
                with patch.object(bundle, "open", side_effect=lambda _i, orig=bundle.open, real=real_info: orig(real)):
                    with self.assertRaisesRegex(ValueError, "ratio"):
                        copy_zip_member_bounded(bundle, lying_info, dest, limits=limits, archive_bytes=len(raw))
            self.assertFalse(dest.exists())

            # Tope por miembro sobre datos incompresibles (os.urandom) ignorando file_size mentiroso.
            incomp_buf = io.BytesIO()
            with zipfile.ZipFile(incomp_buf, "w", zipfile.ZIP_STORED) as bundle:
                bundle.writestr("payload/random.bin", os.urandom(192 * 1024))
            incomp_raw = incomp_buf.getvalue()
            tight_member = ZipExtractionLimits(
                max_members=10, max_member_bytes=128 * 1024, max_total_bytes=1024 * 1024, max_ratio=100
            )
            with zipfile.ZipFile(io.BytesIO(incomp_raw)) as bundle:
                real_incomp = bundle.getinfo("payload/random.bin")
                lying_incomp = zipfile.ZipInfo(real_incomp.filename)
                lying_incomp.file_size = 10
                lying_incomp.compress_size = real_incomp.compress_size
                with patch.object(
                    bundle, "open", side_effect=lambda _i, orig=bundle.open, real=real_incomp: orig(real)
                ):
                    with self.assertRaisesRegex(ValueError, "tamano maximo por miembro"):
                        copy_zip_member_bounded(
                            bundle,
                            lying_incomp,
                            dest,
                            limits=tight_member,
                            archive_bytes=len(incomp_raw),
                        )
            self.assertFalse(dest.exists())

            # Tope total acumulado entre multiples miembros incompresibles (cada miembro < max_member_bytes).
            total_dir = Path(tmp) / "total_stage"
            total_dir.mkdir()
            multi_buf = io.BytesIO()
            with zipfile.ZipFile(multi_buf, "w", zipfile.ZIP_STORED) as bundle:
                for idx in range(3):
                    bundle.writestr(f"payload/part{idx}.bin", os.urandom(64 * 1024))
            multi_raw = multi_buf.getvalue()
            tight_total = ZipExtractionLimits(
                max_members=10,
                max_member_bytes=128 * 1024,
                max_total_bytes=160 * 1024,
                max_ratio=100,
            )
            with zipfile.ZipFile(io.BytesIO(multi_raw)) as bundle:
                total_written = 0
                with self.assertRaisesRegex(ValueError, "tamano total descomprimido"):
                    for idx in range(3):
                        total_written += copy_zip_member_bounded(
                            bundle,
                            bundle.getinfo(f"payload/part{idx}.bin"),
                            total_dir / f"part{idx}.bin",
                            limits=tight_total,
                            total_written=total_written,
                            archive_bytes=len(multi_raw),
                        )
            self.assertFalse((total_dir / "part2.bin").exists())

            # No-regresion: ZIP comprimido normal + archivo vacio (0 bytes) se extrae completo.
            ok_buf = io.BytesIO()
            with zipfile.ZipFile(ok_buf, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("payload/empty.txt", b"")
                bundle.writestr("payload/code.py", ("print('ok')\n" * 200).encode("utf-8"))
            ok_raw = ok_buf.getvalue()
            with zipfile.ZipFile(io.BytesIO(ok_raw)) as bundle:
                written_empty = copy_zip_member_bounded(
                    bundle,
                    bundle.getinfo("payload/empty.txt"),
                    total_dir / "empty.txt",
                    limits=limits,
                    archive_bytes=len(ok_raw),
                )
                written_code = copy_zip_member_bounded(
                    bundle,
                    bundle.getinfo("payload/code.py"),
                    total_dir / "code.py",
                    limits=limits,
                    total_written=written_empty,
                    archive_bytes=len(ok_raw),
                )
            self.assertEqual(written_empty, 0)
            self.assertEqual(written_code, len(("print('ok')\n" * 200).encode("utf-8")))
            self.assertEqual((total_dir / "empty.txt").read_bytes(), b"")

            # Encabezado binario alterado en disco tambien falla cerrado y sin dejar residuo.
            forged = _forge_zip_sizes(raw, "payload/bomb.txt", fake_file_size=10)
            with zipfile.ZipFile(io.BytesIO(forged)) as bundle:
                with self.assertRaises((ValueError, zipfile.BadZipFile)):
                    copy_zip_member_bounded(
                        bundle, bundle.getinfo("payload/bomb.txt"), dest, limits=limits, archive_bytes=len(forged)
                    )
            self.assertFalse(dest.exists())

    def test_release_updater_blocks_forged_header_bomb_many_members_and_traversal_without_partial_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "app"
            install.mkdir()
            (install / "app.txt").write_text("stable-old", encoding="utf-8")
            updater = ReleaseUpdater(install, current_version="1.0.0")

            # 1) Header miente sobre el tamano (10 B declarados en archivo y ZipInfo, 256 KiB reales).
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("payload/app.txt", b"B" * (256 * 1024))
            forged = root / "forged.zip"
            forged.write_bytes(_forge_zip_sizes(buf.getvalue(), "payload/app.txt", fake_file_size=10))
            manifest = _write_release_manifest(root / "forged.json", forged)
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                updater.apply(forged, manifest, allow_unsigned_experimental=True)
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "stable-old")
            self.assertEqual([p for p in root.iterdir() if p.name.startswith("nexo-update-")], [])

            # ZipInfo en memoria que miente (file_size=10, compress_size=999_999_999) sobre flujo real de 256 KiB.
            real_zip = root / "forged-info.zip"
            real_zip.write_bytes(buf.getvalue())
            info_manifest = _write_release_manifest(root / "forged-info.json", real_zip, version="1.1.1")
            original_zipfile = zipfile.ZipFile

            class _LyingZipFile(original_zipfile):  # type: ignore[misc]
                def infolist(self):
                    import copy

                    items = [copy.copy(item) for item in super().infolist()]
                    for item in items:
                        if item.filename == "payload/app.txt":
                            item.file_size = 10
                            item.compress_size = 999_999_999
                    return items

                def open(self, name, mode="r", pwd=None, *, force_zip64=False):
                    target_name = name.filename if isinstance(name, zipfile.ZipInfo) else name
                    return super().open(target_name, mode=mode, pwd=pwd, force_zip64=force_zip64)

            with patch("nexo.updater.zipfile.ZipFile", _LyingZipFile):
                with self.assertRaisesRegex(ValueError, "ratio"):
                    updater.apply(real_zip, info_manifest, allow_unsigned_experimental=True)
            self.assertEqual((install / "app.txt").read_text(encoding="utf-8"), "stable-old")
            self.assertEqual([p for p in root.iterdir() if p.name.startswith("nexo-update-")], [])

            # 2) Miembro enorme comprimible estilo #0311 (8 MiB desde ~8 KiB).
            bomb = root / "bomb.zip"
            with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("payload/huge.bin", b"\x00" * (8 * 1024 * 1024))
            bomb_manifest = _write_release_manifest(root / "bomb.json", bomb, version="1.2.0")
            with self.assertRaises(ValueError):
                updater.apply(bomb, bomb_manifest, allow_unsigned_experimental=True)
            self.assertFalse((install / "huge.bin").exists())

            # 3) Demasiados miembros (tope configurable).
            many = root / "many.zip"
            with zipfile.ZipFile(many, "w") as bundle:
                for idx in range(8):
                    bundle.writestr(f"payload/f{idx}.txt", "ok")
            many_manifest = _write_release_manifest(root / "many.json", many, version="1.3.0")
            tight = ZipExtractionLimits(max_members=4, max_member_bytes=1024, max_total_bytes=4096, max_ratio=100)
            with self.assertRaises(ValueError):
                updater.apply(many, many_manifest, allow_unsigned_experimental=True, limits=tight)
            self.assertFalse((install / "f0.txt").exists())

            # 4) Traversal tras miembro valido: sin extraccion parcial.
            traversal = root / "traversal.zip"
            with zipfile.ZipFile(traversal, "w") as bundle:
                bundle.writestr("payload/good.txt", "ok")
                bundle.writestr("payload/../../outside.txt", "evil")
            trav_manifest = _write_release_manifest(root / "trav.json", traversal, version="1.4.0")
            with self.assertRaises(ValueError):
                updater.apply(traversal, trav_manifest, allow_unsigned_experimental=True)
            self.assertFalse((install / "good.txt").exists())
            self.assertFalse((root / "outside.txt").exists())

    def test_skill_installer_blocks_bombs_forged_headers_many_members_and_traversal(self) -> None:
        manifest_obj = {
            "id": "demo-skill",
            "name": "Demo",
            "version": "1.0.0",
            "api_version": "1",
            "description": "demo",
            "resources": ["resources/data.txt"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = SkillInstaller(root)

            # 1) Miembro comprimible enorme estilo #0301 (12 MiB en pocos KB).
            bomb = root / "skill-bomb.zip"
            with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest_obj))
                bundle.writestr("SKILL.md", "instrucciones")
                bundle.writestr("resources/data.txt", "Z" * (12 * 1024 * 1024))
            with self.assertRaises(ValueError):
                installer.install(bomb)
            self.assertFalse((installer.root / "demo-skill").exists())
            self.assertFalse(installer.state_path.exists())
            self.assertEqual(list(installer.root.glob(".skill-*")) if installer.root.exists() else [], [])

            # 2) Encabezado forjado en binario y ZipInfo mentiroso sobre flujo de 256 KiB.
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest_obj))
                bundle.writestr("SKILL.md", "instrucciones")
                bundle.writestr("resources/data.txt", "Q" * (256 * 1024))
            forged = root / "skill-forged.zip"
            forged.write_bytes(_forge_zip_sizes(buf.getvalue(), "resources/data.txt", fake_file_size=10))
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                installer.install(forged)
            self.assertFalse((installer.root / "demo-skill").exists())

            real_skill = root / "skill-forged-info.zip"
            real_skill.write_bytes(buf.getvalue())
            original_zipfile = zipfile.ZipFile

            class _LyingSkillZip(original_zipfile):  # type: ignore[misc]
                def infolist(self):
                    import copy

                    items = [copy.copy(item) for item in super().infolist()]
                    for item in items:
                        if item.filename == "resources/data.txt":
                            item.file_size = 10
                            item.compress_size = 999_999_999
                    return items

                def open(self, name, mode="r", pwd=None, *, force_zip64=False):
                    target_name = name.filename if isinstance(name, zipfile.ZipInfo) else name
                    return super().open(target_name, mode=mode, pwd=pwd, force_zip64=force_zip64)

            with patch("nexo.skills.installer.zipfile.ZipFile", _LyingSkillZip):
                with self.assertRaisesRegex(ValueError, "ratio"):
                    installer.install(real_skill)
            self.assertFalse((installer.root / "demo-skill").exists())

            # 3) Muchos miembros.
            many_manifest = {**manifest_obj, "resources": [f"resources/r{i}.txt" for i in range(6)]}
            many = root / "skill-many.zip"
            with zipfile.ZipFile(many, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(many_manifest))
                bundle.writestr("SKILL.md", "instrucciones")
                for idx in range(6):
                    bundle.writestr(f"resources/r{idx}.txt", "ok")
            with self.assertRaises(ValueError):
                installer.install(
                    many,
                    limits=ZipExtractionLimits(
                        max_members=4, max_member_bytes=1024 * 1024, max_total_bytes=1024 * 1024
                    ),
                )
            self.assertFalse((installer.root / "demo-skill").exists())

            # 4) Traversal.
            traversal = root / "skill-trav.zip"
            with zipfile.ZipFile(traversal, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps({**manifest_obj, "resources": []}))
                bundle.writestr("SKILL.md", "instrucciones")
                bundle.writestr("references/../../evil.md", "no")
            with self.assertRaises(ValueError):
                installer.install(traversal)
            self.assertFalse((installer.root / "demo-skill").exists())

    def test_extra_manager_blocks_bombs_forged_headers_many_members_and_traversal(self) -> None:
        manifest_obj = {"id": "demo-extra", "version": "1.0.0", "core_version": __version__, "description": "demo"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = ExtraManager(root)

            # 1) Miembro enorme comprimible estilo #0301 (12 MiB en pocos KB).
            bomb = root / "extra-bomb.zip"
            with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest_obj))
                bundle.writestr("payload/blob.bin", b"0" * (12 * 1024 * 1024))
            with self.assertRaises(ValueError):
                manager.install(bomb)
            self.assertFalse((manager.root / "demo-extra").exists())
            self.assertFalse(manager.state_path.exists())

            # 2) Encabezado miente sobre file_size en binario y en ZipInfo sobre flujo de 256 KiB.
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest_obj))
                bundle.writestr("payload/blob.bin", b"X" * (256 * 1024))
            forged = root / "extra-forged.zip"
            forged.write_bytes(_forge_zip_sizes(buf.getvalue(), "payload/blob.bin", fake_file_size=10))
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                manager.install(forged)
            self.assertFalse((manager.root / "demo-extra").exists())

            real_extra = root / "extra-forged-info.zip"
            real_extra.write_bytes(buf.getvalue())
            original_zipfile = zipfile.ZipFile

            class _LyingExtraZip(original_zipfile):  # type: ignore[misc]
                def infolist(self):
                    import copy

                    items = [copy.copy(item) for item in super().infolist()]
                    for item in items:
                        if item.filename == "payload/blob.bin":
                            item.file_size = 10
                            item.compress_size = 999_999_999
                    return items

                def open(self, name, mode="r", pwd=None, *, force_zip64=False):
                    target_name = name.filename if isinstance(name, zipfile.ZipInfo) else name
                    return super().open(target_name, mode=mode, pwd=pwd, force_zip64=force_zip64)

            with patch("nexo.extras.manager.zipfile.ZipFile", _LyingExtraZip):
                with self.assertRaisesRegex(ValueError, "ratio"):
                    manager.install(real_extra)
            self.assertFalse((manager.root / "demo-extra").exists())

            # 3) Muchos miembros.
            many = root / "extra-many.zip"
            with zipfile.ZipFile(many, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest_obj))
                for idx in range(6):
                    bundle.writestr(f"payload/f{idx}.txt", "ok")
            with self.assertRaises(ValueError):
                manager.install(
                    many,
                    limits=ZipExtractionLimits(
                        max_members=4, max_member_bytes=1024 * 1024, max_total_bytes=1024 * 1024
                    ),
                )
            self.assertFalse((manager.root / "demo-extra").exists())

            # 4) Traversal tras miembro valido.
            traversal = root / "extra-trav.zip"
            with zipfile.ZipFile(traversal, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest_obj))
                bundle.writestr("payload/good.txt", "ok")
                bundle.writestr("payload/../../outside.txt", "evil")
            with self.assertRaises(ValueError):
                manager.install(traversal)
            self.assertFalse((manager.root / "demo-extra").exists())
            self.assertFalse((root / "outside.txt").exists())


class T24WebDnsRebindingAndHttpTests(unittest.TestCase):
    def test_urllib_fetch_pins_validated_ip_and_preserves_sni_when_dns_rebinds(self) -> None:
        calls = 0
        records: dict[str, object] = {}
        sockets_created: list[_FakeSocket] = []

        def fake_getaddrinfo(host: str, port: int, **_kwargs: object):
            nonlocal calls
            calls += 1
            if calls == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

        def fake_socket(*_args: object, **_kwargs: object) -> _FakeSocket:
            sock = _FakeSocket(
                [b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 7\r\n\r\npinned!"],
                records,
            )
            sockets_created.append(sock)
            return sock

        def fake_wrap_socket(ctx: ssl.SSLContext, sock: _FakeSocket, *, server_hostname: str = "") -> _FakeSocket:
            records["sni_hostname"] = server_hostname
            records["check_hostname"] = ctx.check_hostname
            return sock

        with (
            patch("nexo.web_tools.socket.getaddrinfo", side_effect=fake_getaddrinfo),
            patch("nexo.web_tools.socket.socket", side_effect=fake_socket),
            patch.object(ssl.SSLContext, "wrap_socket", autospec=True, side_effect=fake_wrap_socket),
        ):
            response = _urllib_fetch("https://rebind.example/docs")

        self.assertEqual(response.text, "pinned!")
        self.assertEqual(records["connects"], [("93.184.216.34", 443)])
        self.assertEqual(records["sni_hostname"], "rebind.example")
        self.assertTrue(records["check_hostname"])
        sent_blob = b"".join(records["sent"])  # type: ignore[arg-type]
        self.assertIn(b"Host: rebind.example\r\n", sent_blob)

    def test_same_origin_redirect_revalidates_dns_and_blocks_rebinding_to_loopback(self) -> None:
        calls = 0
        records: dict[str, object] = {}

        def fake_getaddrinfo(host: str, port: int, **_kwargs: object):
            nonlocal calls
            calls += 1
            if calls == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

        def fake_socket(*_args: object, **_kwargs: object) -> _FakeSocket:
            return _FakeSocket(
                [b"HTTP/1.1 302 Found\r\nLocation: /admin\r\nContent-Length: 0\r\n\r\n"],
                records,
            )

        with (
            patch("nexo.web_tools.socket.getaddrinfo", side_effect=fake_getaddrinfo),
            patch("nexo.web_tools.socket.socket", side_effect=fake_socket),
        ):
            with self.assertRaisesRegex(RuntimeError, "host_no_publico"):
                _urllib_fetch("http://rebind.example/start")

        # Solo ocurrio la primera conexion publica; el redirect a 127.0.0.1 nunca abrio socket.
        self.assertEqual(records["connects"], [("93.184.216.34", 80)])
        self.assertGreaterEqual(calls, 2)

        # Tambien directo sobre _SameOriginRedirectHandler: cross-origin bloquea y rebind bloquea.
        handler = _SameOriginRedirectHandler()
        req = urllib.request.Request("https://rebind.example/start")
        self.assertIsNone(
            handler.redirect_request(
                req,
                io.BytesIO(),
                302,
                "Found",
                http.client.HTTPMessage(),
                "http://127.0.0.1/admin",
            )
        )
        with patch("nexo.web_tools.socket.getaddrinfo", side_effect=fake_getaddrinfo):
            calls = 1  # siguiente resolucion devuelve 127.0.0.1
            with self.assertRaisesRegex(RuntimeError, "host_no_publico"):
                handler.redirect_request(req, io.BytesIO(), 302, "Found", http.client.HTTPMessage(), "/admin")

    def test_http_post_without_content_type_returns_415_and_unauth_burst_never_throttles_valid_token(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        root = workspace_root / ".test_tmp" / f"sec-debts-http-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            data_dir = root / ".chatbot_data" / "test"
            runtime = AgentRuntime.for_project(
                project_root=root,
                data_dir=data_dir,
                event_bus=EventBus.for_data_dir(data_dir),
                operational_memory=OperationalMemory.for_data_dir(data_dir),
            )
            with patch("nexo.http_handlers.transport.time.monotonic", return_value=1000.0):
                server, port = start_loopback_server(runtime, auth_token="valid-secret-token")
                try:
                    base = f"http://127.0.0.1:{port}"
                    # 1) POST autenticado SIN Content-Type -> 415 y cero mutacion de estado (#0300).
                    req_no_ct = urllib.request.Request(
                        f"{base}/jobs",
                        data=json.dumps({"kind": "task", "objective": "no-ct", "query": "no-ct"}).encode(),
                        headers={"X-Nexo-Token": "valid-secret-token"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as no_ct_err:
                        urllib.request.urlopen(req_no_ct, timeout=5)
                    self.assertEqual(no_ct_err.exception.code, 415)
                    no_ct_err.exception.close()
                    self.assertEqual(runtime.list_jobs(), ())

                    # 2) Cabecera enganosa text/plain; application/json -> 415.
                    req_bad_ct = urllib.request.Request(
                        f"{base}/jobs",
                        data=b'{"kind":"task"}',
                        headers={"X-Nexo-Token": "valid-secret-token", "Content-Type": "text/plain; application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as bad_ct_err:
                        urllib.request.urlopen(req_bad_ct, timeout=5)
                    self.assertEqual(bad_ct_err.exception.code, 415)
                    bad_ct_err.exception.close()

                    # 3) Rafaga de RATE_LIMIT_MAX_REQUESTS sin token (#0308):
                    # los intentos sin token reciben 401 y luego 429 en su propia cubeta.
                    for _ in range(RATE_LIMIT_MAX_REQUESTS):
                        with self.assertRaises(urllib.error.HTTPError) as unauth_err:
                            urllib.request.urlopen(urllib.request.Request(f"{base}/status"), timeout=5)
                        self.assertEqual(unauth_err.exception.code, 401)
                        unauth_err.exception.close()

                    with self.assertRaises(urllib.error.HTTPError) as throttled_unauth:
                        urllib.request.urlopen(urllib.request.Request(f"{base}/status"), timeout=5)
                    self.assertEqual(throttled_unauth.exception.code, 429)
                    throttled_unauth.exception.close()

                    # 4) Inmediatamente, una peticion con token valido NO recibe 429 y funciona.
                    with urllib.request.urlopen(
                        urllib.request.Request(f"{base}/status", headers={"X-Nexo-Token": "valid-secret-token"}),
                        timeout=5,
                    ) as ok_status:
                        self.assertEqual(ok_status.status, 200)

                    req_ok_post = urllib.request.Request(
                        f"{base}/jobs",
                        data=json.dumps({"kind": "task", "objective": "auth-ok", "query": "auth-ok"}).encode(),
                        headers={
                            "X-Nexo-Token": "valid-secret-token",
                            "Content-Type": "application/json; charset=utf-8",
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req_ok_post, timeout=5) as ok_post:
                        self.assertEqual(ok_post.status, 201)
                    self.assertEqual(len(runtime.list_jobs()), 1)

                    # 5) La cubeta autenticada sigue teniendo su propio limite independiente (4 ya usadas).
                    for _ in range(RATE_LIMIT_MAX_REQUESTS - 4):
                        with urllib.request.urlopen(
                            urllib.request.Request(f"{base}/status", headers={"X-Nexo-Token": "valid-secret-token"}),
                            timeout=5,
                        ) as resp:
                            self.assertEqual(resp.status, 200)
                    with self.assertRaises(urllib.error.HTTPError) as throttled_auth:
                        urllib.request.urlopen(
                            urllib.request.Request(f"{base}/status", headers={"X-Nexo-Token": "valid-secret-token"}),
                            timeout=5,
                        )
                    self.assertEqual(throttled_auth.exception.code, 429)
                    throttled_auth.exception.close()
                finally:
                    server.shutdown()
                    server.server_close()

            # 6) Un segundo servidor inicia con cubetas limpias (reset en _handler_for_server).
            server2, port2 = start_loopback_server(runtime, auth_token="valid-secret-token-2")
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(
                        f"http://127.0.0.1:{port2}/status",
                        headers={"X-Nexo-Token": "valid-secret-token-2"},
                    ),
                    timeout=5,
                ) as ok_reset:
                    self.assertEqual(ok_reset.status, 200)
            finally:
                server2.shutdown()
                server2.server_close()
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)

    def test_preview_archive_and_plugin_packages_block_forged_headers_and_bombs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) Skill preview con payload >100:1 debe rechazarse antes de instalar.
            skill_bomb = root / "skill-bomb.zip"
            with zipfile.ZipFile(skill_bomb, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "id": "bomb-skill",
                            "name": "Bomb Skill",
                            "version": "1.0.0",
                            "instructions": "SKILL.md",
                        }
                    ),
                )
                bundle.writestr("SKILL.md", b"A" * (256 * 1024))
            with self.assertRaisesRegex(ValueError, "ratio"):
                preview_archive(skill_bomb, "skill")

            # 2) manifest.json > 64 KiB rechazado aunque ZipInfo mienta file_size=10 (y tambien header binario forjado).
            forged_manifest_zip = root / "forged-manifest.zip"
            incompressible = os.urandom(36_000).hex()
            with zipfile.ZipFile(forged_manifest_zip, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("manifest.json", json.dumps({"id": "x", "pad": incompressible}))
            original_zipfile = zipfile.ZipFile

            class _LyingPreviewZipFile(original_zipfile):  # type: ignore[misc]
                _bypass_fake = False

                def getinfo(self, name):
                    import copy

                    info = super().getinfo(name)
                    if self._bypass_fake:
                        return info
                    fake = copy.copy(info)
                    fake.file_size = 10
                    return fake

                def open(self, name, mode="r", pwd=None, *, force_zip64=False):
                    target_name = name.filename if isinstance(name, zipfile.ZipInfo) else name
                    self._bypass_fake = True
                    try:
                        return super().open(target_name, mode=mode, pwd=pwd, force_zip64=force_zip64)
                    finally:
                        self._bypass_fake = False

            with patch("nexo.bridge.handlers.library_actions_packages.zipfile.ZipFile", _LyingPreviewZipFile):
                with self.assertRaisesRegex(ValueError, "Manifest demasiado grande"):
                    preview_archive(forged_manifest_zip, "extra")
            forged_manifest_zip.write_bytes(
                _forge_zip_sizes(forged_manifest_zip.read_bytes(), "manifest.json", fake_file_size=10)
            )
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                preview_archive(forged_manifest_zip, "extra")

            # 3) Plugin con README >100:1 y ZipInfo/header forjado rechazado antes de validar codigo.
            plugin_bomb = root / "plugin-bomb.zip"
            with zipfile.ZipFile(plugin_bomb, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr(
                    "demo.py",
                    "from nexo.commands.base import CommandPlugin, CommandResult\n"
                    "MANIFEST = {'name':'p','version':'1.0.0','author':'t','description':'d','commands':['/p']}\n"
                    "class P(CommandPlugin):\n"
                    "    def handle(self, u, c): return CommandResult(handled=False)\n",
                )
                bundle.writestr("README.md", b"0" * (256 * 1024))
            with self.assertRaisesRegex(ValueError, "ratio"):
                PluginPackages(root / "ws").preview(plugin_bomb, validate_plugin)
            plugin_bomb.write_bytes(_forge_zip_sizes(plugin_bomb.read_bytes(), "README.md", fake_file_size=10))
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                PluginPackages(root / "ws").preview(plugin_bomb, validate_plugin)

    def test_managed_runtime_update_blocks_oversized_or_symlink_marker_before_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            install_root = root / "managed"
            updates = inbox(data_dir)
            updates.mkdir(parents=True, exist_ok=True)
            updater = ReleaseUpdater(install_root, current_version="1.0.0")

            # Caso 1: marcador bomba (> 64 KiB / ratio > 100:1) rechazado antes de updater.apply.
            archive, manifest = updates / "pkg-bomb.zip", updates / "pkg-bomb.json"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr(
                    f"payload/{RUNTIME_MARKER}",
                    json.dumps({"schema": "nexo.managed_runtime", "product": "nexo-agent", "version": "1.1.0"})
                    + (" " * (80 * 1024)),
                )
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            manifest_payload = {
                "product": "nexo-agent",
                "version": "1.1.0",
                "channel": "stable",
                "archive_sha256": digest,
            }
            manifest.write_bytes(json.dumps(manifest_payload).encode("utf-8"))
            package_paths(data_dir, "pkg-bomb")
            manifest_hash = hashlib.sha256(manifest.read_bytes()).hexdigest()
            with patch.object(updater, "apply") as mock_apply:
                with self.assertRaises(ValueError):
                    apply_package(data_dir, "pkg-bomb", updater, manifest_payload, manifest_hash)
            mock_apply.assert_not_called()

            # Caso 2: marcador marcado como symlink en ZIP rechazado antes de updater.apply.
            archive2, manifest2 = updates / "pkg-link.zip", updates / "pkg-link.json"
            with zipfile.ZipFile(archive2, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                info = zipfile.ZipInfo(f"payload/{RUNTIME_MARKER}")
                info.external_attr = 0o120777 << 16
                bundle.writestr(info, "/etc/passwd")
            manifest_payload2 = {
                "product": "nexo-agent",
                "version": "1.1.0",
                "channel": "stable",
                "archive_sha256": hashlib.sha256(archive2.read_bytes()).hexdigest(),
            }
            manifest2.write_bytes(json.dumps(manifest_payload2).encode("utf-8"))
            manifest_hash2 = hashlib.sha256(manifest2.read_bytes()).hexdigest()
            with patch.object(updater, "apply") as mock_apply2:
                with self.assertRaisesRegex(ValueError, "update_marker_invalid"):
                    apply_package(data_dir, "pkg-link", updater, manifest_payload2, manifest_hash2)
            mock_apply2.assert_not_called()

    def test_git_workflow_urllib_pins_validated_ip_and_blocks_dns_rebinding_on_redirect(self) -> None:
        # 1) IP privada no loopback (metadata cloud) bloqueada desde inicio.
        with self.assertRaisesRegex(GitRemoteError, "bloqueada"):
            _urllib_json_request("GET", "http://169.254.169.254/latest/meta-data", _github_headers("ghp_x"), None)

        # 2) Conexión directa fija IP pública y preserva SNI/Host cuando el DNS cambia luego.
        calls = 0
        records: dict[str, object] = {}

        def fake_getaddrinfo(host: str, port: int, **_kwargs: object):
            nonlocal calls
            calls += 1
            if calls == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

        def fake_wrap_socket(_ctx: ssl.SSLContext, sock: _FakeSocket, *, server_hostname: str = "") -> _FakeSocket:
            records["sni_hostname"] = server_hostname
            return sock

        with (
            patch("nexo.web_tools.socket.getaddrinfo", side_effect=fake_getaddrinfo),
            patch(
                "nexo.web_tools.socket.socket",
                side_effect=lambda *_a, **_kw: _FakeSocket(
                    [b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 10\r\n\r\n{"ok":123}'],
                    records,
                ),
            ),
            patch.object(ssl.SSLContext, "wrap_socket", autospec=True, side_effect=fake_wrap_socket),
        ):
            payload = _urllib_json_request("GET", "https://rebind.example/repos/a/b", _github_headers("ghp_x"), None)

        self.assertEqual(payload, {"ok": 123})
        self.assertEqual(records["connects"], [("93.184.216.34", 443)])
        self.assertEqual(records["sni_hostname"], "rebind.example")

        # 3) Redirect same-origin cuando DNS rebindea a 127.0.0.1 se bloquea sin abrir 2.o socket.
        calls = 0
        redir_records: dict[str, object] = {}
        with (
            patch("nexo.web_tools.socket.getaddrinfo", side_effect=fake_getaddrinfo),
            patch(
                "nexo.web_tools.socket.socket",
                side_effect=lambda *_a, **_kw: _FakeSocket(
                    [b"HTTP/1.1 301 Moved Permanently\r\nLocation: /repos/c/d\r\nContent-Length: 0\r\n\r\n"],
                    redir_records,
                ),
            ),
        ):
            with self.assertRaises(GitRemoteError):
                _urllib_json_request("GET", "http://rebind.example/repos/a/b", _github_headers("ghp_x"), None)
        self.assertEqual(redir_records["connects"], [("93.184.216.34", 80)])

    def test_runtime_action_post_routes_drain_body_without_connection_abort(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        root = workspace_root / ".test_tmp" / f"sec-debts-drain-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            data_dir = root / ".chatbot_data" / "test"
            runtime = AgentRuntime.for_project(
                project_root=root,
                data_dir=data_dir,
                event_bus=EventBus.for_data_dir(data_dir),
                operational_memory=OperationalMemory.for_data_dir(data_dir),
            )
            server, port = start_loopback_server(runtime, auth_token="drain-token")
            try:
                base = f"http://127.0.0.1:{port}"
                for path in (
                    "/approvals/missing-job/reject",
                    "/missions/missing-job/cancel",
                    "/missions/missing-job/resume",
                    "/missions/missing-job/unknown",
                ):
                    with self.subTest(path=path):
                        req = urllib.request.Request(
                            f"{base}{path}",
                            data=b"{}",
                            headers={"X-Nexo-Token": "drain-token", "Content-Type": "application/json"},
                            method="POST",
                        )
                        with self.assertRaises(urllib.error.HTTPError) as err:
                            urllib.request.urlopen(req, timeout=5)
                        self.assertEqual(err.exception.code, 404)
                        err.exception.close()
            finally:
                server.shutdown()
                server.server_close()
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
