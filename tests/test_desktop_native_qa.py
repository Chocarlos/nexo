from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from scripts.seed_desktop_qa import seed_history, seed_project


def test_seed_rejects_unmarked_or_existing_profiles() -> None:
    with tempfile.TemporaryDirectory(prefix="nexo-renderer-profile-") as directory:
        profile = Path(directory)
        with pytest.raises((ValueError, FileNotFoundError)):
            seed_history(profile)
        (profile / ".nexo-qa-profile").write_text("native-renderer\n", encoding="utf-8")
        (profile / "conversations").mkdir()
        with pytest.raises(ValueError, match="existing"):
            seed_history(profile)


def test_seed_records_full_dataset_reports_runtime_count_and_refuses_second_run() -> None:
    with tempfile.TemporaryDirectory(prefix="nexo-renderer-profile-") as directory:
        profile = Path(directory)
        (profile / ".nexo-qa-profile").write_text("native-renderer\n", encoding="utf-8")
        result = seed_history(profile)
        assert result["conversationId"] == "qa-history"
        assert result["messages"] == 10_000
        assert isinstance(result["restoredMessages"], int)
        assert 0 < result["restoredMessages"] <= 10_000
        with pytest.raises(ValueError, match="existing"):
            seed_history(profile)


def test_seed_rejects_unbounded_dataset() -> None:
    with tempfile.TemporaryDirectory(prefix="nexo-renderer-profile-") as directory:
        profile = Path(directory)
        (profile / ".nexo-qa-profile").write_text("native-renderer\n", encoding="utf-8")
        with pytest.raises(ValueError, match="fixed"):
            seed_history(profile, 1_000_000)


def test_project_fixture_uses_a_real_scoped_catalog_inside_qa_profile() -> None:
    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_scope import ConversationScopeStore

    with (
        tempfile.TemporaryDirectory(prefix="nexo-renderer-profile-") as directory,
        tempfile.TemporaryDirectory(prefix="nexo-renderer-project-") as project_directory,
    ):
        profile = Path(directory)
        project = Path(project_directory)
        (profile / ".nexo-qa-profile").write_text("native-renderer\n", encoding="utf-8")
        seeded = seed_project(profile, project)
        assert seeded["files"] == 3 and seeded["workspaceSkill"] == "qa-skill"
        assert (project / "skills" / "qa-skill" / "SKILL.md").is_file()
        summary = ConversationCatalog(ConversationScopeStore(profile)).get("qa-project")
        assert summary.project_id is not None
        assert str(summary.primary_working_directory) == str(project.resolve())
        with pytest.raises(ValueError, match="existing"):
            seed_project(profile, project)
