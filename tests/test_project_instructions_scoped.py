from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.project_instructions import (
    load_project_instructions,
    load_scoped_project_instructions,
    render_scoped_instructions,
)
from tests.fake_model_providers import FakeOllamaProvider
from tests.test_filesystem_services import _create_directory_link, _remove_directory_link


def test_layers_are_versioned_prioritized_scoped_and_redacted(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("root rules", encoding="utf-8")
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "CODEX.md").write_text(f"scope {name}\npassword=redact-this", encoding="utf-8")
    (tmp_path / "a" / "README.md").write_text("lower priority ignored", encoding="utf-8")
    layers = load_scoped_project_instructions(tmp_path, ["a/new.py", "b"])
    assert [layer.scope_rel_dir for layer in layers] == [".", "a", "b"]
    assert [layer.path for layer in layers] == ["AGENTS.md", "a/CODEX.md", "b/CODEX.md"]
    assert all(len(layer.sha256_prefix) == 12 and layer.mtime_utc.endswith("+00:00") for layer in layers)
    rendered = render_scoped_instructions(layers, max_chars=1200)
    assert "ambito a" in rendered and "ambito b" in rendered
    assert "redact-this" not in rendered and "lower priority" not in rendered

    (tmp_path / "a" / "CODEX.md").write_text("edited", encoding="utf-8")
    current = load_scoped_project_instructions(tmp_path, ["a/new.py"])
    assert current[-1].sha256_prefix != layers[1].sha256_prefix
    assert current[-1].content == "edited"


def test_duplicate_content_keeps_both_provenances_and_output_is_bounded(tmp_path: Path) -> None:
    for name in ("first", "second"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "NEXO.md").write_text("shared directive " * 400, encoding="utf-8")
    layers = load_scoped_project_instructions(tmp_path, ["first", "second"], max_total_chars=1000)
    assert sum(len(layer.content) for layer in layers) <= 1000
    assert layers[0].truncated
    assert layers[1].scope_rel_dir == "second" and layers[1].duplicate_of == "first/NEXO.md"
    assert len(render_scoped_instructions(layers, max_chars=400)) <= 400


def test_instruction_paths_never_follow_outside_links(tmp_path: Path) -> None:
    root, outside = tmp_path / "work", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "NEXO.md").write_text("LOCAL_ROOT", encoding="utf-8")
    (outside / "NEXO.md").write_text("PRIVATE_OUTSIDE_RULES", encoding="utf-8")
    link = root / "remote"
    _create_directory_link(link, outside)
    try:
        assert [layer.path for layer in load_scoped_project_instructions(root, ["remote/file.py", "../outside"])] == [
            "NEXO.md"
        ]
        assert load_project_instructions(root).content == "LOCAL_ROOT"
    finally:
        _remove_directory_link(link)


def test_real_turn_exposes_instructions_for_the_selected_branch_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    monkeypatch.setenv("EMBEDDINGS_ENABLED", "0")
    (tmp_path / ".git").mkdir()
    for name, sentinel in (("catalog", "CATALOG_RULE_SENTINEL"), ("shipping", "SHIPPING_RULE_SENTINEL")):
        path = tmp_path / name
        path.mkdir()
        (path / "NEXO.md").write_text(sentinel, encoding="utf-8")
        (path / "example.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    engine = ChatbotEngine._create_for_project(Settings(workspace_path=tmp_path), tmp_path)
    observed = []

    class CapturingProvider(FakeOllamaProvider):
        def generate(self, request):
            observed.append(request)
            return super().generate(request)

    providers = {
        profile.alias: CapturingProvider(alias=profile.alias, model=profile.model, response_text="El valor es 42.")
        for profile in engine.model_registry.iter_profiles()
    }
    with (
        patch.dict(engine.model_caller.providers.providers, providers, clear=True),
        patch.object(engine, "_run_agentic_prepass", return_value=None),
    ):
        assert engine.process('Explica @"catalog/example.py"', mission_mode="EXPLORE")
    rendered = "\n".join(repr(item.messages) for item in observed)
    assert "CATALOG_RULE_SENTINEL" in rendered and "catalog/NEXO.md" in rendered
    assert "SHIPPING_RULE_SENTINEL" not in rendered
