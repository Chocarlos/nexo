"""Seed synthetic history in a fresh, marked native QA profile only."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def fresh_profile(profile: Path) -> Path:
    resolved = profile.resolve(strict=True)
    temporary = Path(tempfile.gettempdir()).resolve(strict=True)
    if not resolved.is_relative_to(temporary) or not resolved.name.startswith("nexo-renderer-profile-"):
        raise ValueError("Only temporary native QA profiles are allowed")
    if profile.is_symlink() or getattr(profile, "is_junction", lambda: False)():
        raise ValueError("QA profile must not be a link")
    marker = resolved / ".nexo-qa-profile"
    if marker.is_symlink() or marker.read_text(encoding="utf-8") != "native-renderer\n":
        raise ValueError("Missing native QA profile marker")
    if (resolved / "conversations").exists() or (resolved / "conversation_catalog.json").exists():
        raise ValueError("Refusing to seed an existing conversation profile")
    return resolved


def seed_history(profile: Path, count: int = 10_000) -> dict[str, object]:
    resolved = fresh_profile(profile)
    if count != 10_000:
        raise ValueError("Only the fixed 10000-message dataset is supported")

    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_scope import ConversationScopeStore
    from nexo.storage import PersistedState, ProjectStateStore

    scopes = ConversationScopeStore(resolved)
    catalog = ConversationCatalog(scopes)
    conversation = catalog.create("qa-history", title="QA historial 10000", activate=True)
    state = ProjectStateStore(scopes.conversation_dir(conversation.conversation_id) / "runtime" / "state.json")
    state.save(
        PersistedState(
            mode="programacion",
            messages=[
                {"role": "user" if index % 2 == 0 else "assistant", "content": f"QA history message {index:05d}"}
                for index in range(count)
            ],
        )
    )
    return {
        "conversationId": conversation.conversation_id,
        "messages": len(json.loads(state.state_file.read_text(encoding="utf-8"))["messages"]),
        # Contexto del modelo: acotado a proposito (MAX_PERSISTED_MESSAGES); no es el historial.
        "contextMessages": len(state.load("programacion").messages),
        "restoredMessages": _product_history_total(state.state_file, conversation.conversation_id),
    }


def _product_history_total(state_file: Path, conversation_id: str) -> int:
    """Lo que importara el transcript de producto, medido sobre una copia para no migrar el perfil."""

    import shutil
    import tempfile

    from nexo.transcript import TranscriptStore

    with tempfile.TemporaryDirectory(prefix="nexo-qa-transcript-") as temporary:
        copy = Path(temporary) / "state.json"
        shutil.copyfile(state_file, copy)
        store = TranscriptStore(Path(temporary) / "transcript.sqlite3", conversation_id)
        store.migrate_legacy(copy)
        return int(store.page(limit=1)["total"])


def seed_project(profile: Path, project_root: Path | None = None) -> dict[str, object]:
    resolved = fresh_profile(profile)
    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_scope import ConversationScopeStore

    project = project_root or Path(tempfile.mkdtemp(prefix="nexo-renderer-project-"))
    if project.is_symlink() or getattr(project, "is_junction", lambda: False)():
        raise ValueError("QA project must not be a link")
    project = project.resolve(strict=True)
    if (
        not project.is_relative_to(Path(tempfile.gettempdir()).resolve(strict=True))
        or not project.name.startswith("nexo-renderer-project-")
        or project.is_relative_to(resolved)
        or any(project.iterdir())
    ):
        raise ValueError("QA project needs a separate empty temporary directory")
    (project / "greeting.py").write_text('def greet():\n    return "hello"\n', encoding="utf-8")
    (project / "consumer.py").write_text(
        "from greeting import greet\n\ndef run():\n    return greet()\n", encoding="utf-8"
    )
    (project / "test_greeting.py").write_text(
        'from greeting import greet\n\ndef test_greet():\n    assert greet() == "hello"\n', encoding="utf-8"
    )
    _install_workspace_skill(project)
    scopes = ConversationScopeStore(resolved)
    catalog = ConversationCatalog(scopes)
    conversation = catalog.create("qa-project", title="QA proyecto aislado", activate=True)
    scope = scopes.get_or_create(conversation.conversation_id)
    scopes.save(scope.open_as_project(project, data_root=resolved))
    return {
        "conversationId": conversation.conversation_id,
        "project": str(project),
        "files": 3,
        "workspaceSkill": "qa-skill",
    }


def _install_workspace_skill(project: Path) -> None:
    """Skill declarativa del proyecto QA, instalada con el instalador real, para retirarla desde Biblioteca."""

    from nexo.skills import SkillInstaller

    with tempfile.TemporaryDirectory(prefix="nexo-qa-skill-") as temporary:
        source = Path(temporary)
        manifest = {
            "id": "qa-skill",
            "name": "QA Skill",
            "version": "1.0.0",
            "api_version": "1",
            "description": "Skill declarativa de aceptacion nativa",
        }
        (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (source / "SKILL.md").write_text("Instrucciones de QA.\n", encoding="utf-8")
        SkillInstaller(project).install(source)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--scenario", choices=("history", "project", "ola4"), default="history")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    fixture = seed_history(args.profile) if args.scenario == "history" else seed_project(args.profile)
    if args.scenario == "ola4":
        from seed_desktop_qa_ola4 import seed_ola4

        fixture["ola4"] = seed_ola4(args.profile, fixture)
    print(json.dumps(fixture))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
