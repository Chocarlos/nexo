"""Fixtures de Ola 4, exclusivamente dentro del perfil/proyecto temporal de QA."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import tempfile
import zipfile
from pathlib import Path


def seed_ola4(profile: Path, fixture: dict) -> dict:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from nexo.autonomy import MissionStatus
    from nexo.bridge.handlers.library_actions_packages import validate_plugin
    from nexo.bridge.managed_runtime_updates import MARKER
    from nexo.bridge.mission_projection import MissionTracker
    from nexo.core import ChatbotEngine
    from nexo.git_workflow import managed_worktree_root
    from nexo.intent_classifier import IntentClassification, IntentKind
    from nexo.mcp_approval_broker import McpApprovalBroker
    from nexo.plugin_packages import PluginPackages
    from nexo.updater import ReleaseManifest, _signature_payload

    root = Path(fixture["project"])
    if not root.name.startswith("nexo-renderer-project-") or not profile.name.startswith("nexo-renderer-profile-"):
        raise ValueError("Solo fixtures temporales de QA")
    engine = ChatbotEngine.create_for_conversation(
        conversation_id=fixture["conversationId"],
        data_root=profile,
        primary_working_directory=root,
        open_as_project=True,
        resume_jobs=False,
    )
    data = engine.project_context.profile.data_dir
    engine.operational_memory.record_failure(module_path="greeting.py", error_signature="QA forget pattern")
    pending = McpApprovalBroker(ttl_seconds=3600, approvals_dir=data / "mcp_approvals").create(
        "write_file", {"path": "qa.txt", "content": "QA private payload"}, "workspace_write", "confirm_strict"
    )
    McpApprovalBroker(ttl_seconds=3600, approvals_dir=data / "mcp_approvals").create(
        "delete_file", {"path": "qa-never-delete.txt"}, "workspace_write", "confirm_strict"
    )
    tracker = MissionTracker(engine, fixture["conversationId"], "qa-resume", lambda _: None)
    mission = engine.mission_controller.create_mission(
        "QA reanudar y cancelar",
        IntentClassification(kind=IntentKind.AUTONOMOUS_MISSION, confidence=1.0, mission_mode="BUILD"),
    )
    job = engine.agent_runtime.create_job(
        kind="task",
        objective="QA bounded continuation",
        input_query="Responde hola",
        artifacts={"mission_id": mission.mission_id, "conversation_id": fixture["conversationId"]},
    )
    from dataclasses import replace

    engine.agent_runtime.job_store.save(replace(job, status="blocked"))
    mission.transition(MissionStatus.BLOCKED, reason="QA pause")
    engine.mission_controller.save(mission)
    tracker.finish()
    archive = profile / "qa-plugin.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "demo.py",
            "from nexo.commands.base import CommandPlugin, CommandResult\n"
            "MANIFEST = {'name':'qa-plugin','version':'1.0.0','author':'QA','description':'Native QA', 'commands':['/qa-plugin']}\n"
            "class Demo(CommandPlugin):\n def handle(self, user_input, context):\n  return CommandResult(handled=False)\n",
        )
    PluginPackages(root).install(
        archive, expected_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(), validate=validate_plugin
    )

    # Git solo recibe el proyecto sintetico; nunca se opera sobre el checkout de Nexo.
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=Native QA", "-c", "user.email=qa@example.invalid", *args],
            cwd=root,
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    git("add", "greeting.py", "consumer.py", "test_greeting.py")
    git("commit", "-q", "-m", "QA fixture")
    worktree = managed_worktree_root(root) / "qa-delete"
    git("worktree", "add", "-q", "-b", "qa-delete", str(worktree))

    key = Ed25519PrivateKey.generate()

    def b64(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).decode().rstrip("=")

    def sign(payload: dict) -> str:
        return b64(key.sign(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()))

    public = b64(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    payload = {"edition": "professional", "license_type": "license", "license_id": "native-qa-only"}
    license_doc = {
        "schema": "nexo.license",
        "version": "1.0",
        "algorithm": "ed25519",
        "key_id": "qa",
        "payload": payload,
        "signature": sign(payload),
    }
    # El indice de rollback (`.nexo-rollback`) vive junto a la instalacion, en su carpeta padre: con la instalacion
    # directamente en %TEMP% todas las corridas compartian el mismo indice y una corrida interrumpida entre el
    # «aplicar» y el «deshacer» dejaba un residuo que hacia fallar a todas las siguientes.
    container = Path(tempfile.mkdtemp(prefix="nexo-renderer-runtime-"))
    installation = container / "installation"
    installation.mkdir()
    (installation / "app.txt").write_text("old", encoding="utf-8")
    (installation / MARKER).write_text(
        json.dumps({"schema": "nexo.managed_runtime", "product": "nexo-agent", "version": "9.0.0"}), encoding="utf-8"
    )
    updates = data / "updates"
    updates.mkdir(exist_ok=True)
    release = updates / "release.zip"
    with zipfile.ZipFile(release, "w") as bundle:
        bundle.writestr("payload/app.txt", "new")
        bundle.writestr(
            f"payload/{MARKER}",
            json.dumps({"schema": "nexo.managed_runtime", "product": "nexo-agent", "version": "9.1.0"}),
        )
    manifest = {
        "product": "nexo-agent",
        "version": "9.1.0",
        "channel": "stable",
        "platforms": ["any"],
        "architectures": ["any"],
        "archive_sha256": hashlib.sha256(release.read_bytes()).hexdigest(),
        "signed": True,
        "key_id": "qa",
        "signature": "placeholder",
    }
    manifest["signature"] = sign(_signature_payload(ReleaseManifest.from_object(manifest)))
    (updates / "release.json").write_text(json.dumps(manifest), encoding="utf-8")
    return {
        "licenseDocument": license_doc,
        "installation": str(installation),
        "worktree": str(worktree),
        "mcpId": pending.approval_id,
        "environment": {
            "NEXO_LICENSE_PUBLIC_KEYS": json.dumps({"qa": public}),
            "NEXO_MANAGED_RUNTIME_ROOT": str(installation),
        },
    }
