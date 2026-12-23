from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest

from nexo.cancellation import OperationCancelled, cancellation_scope
from nexo.conversation_scope import PermissionMode
from nexo.file_mutation import FileMutationService
from nexo.filesystem_scope import GuardedParent, ResolvedFilesystemPath
from nexo.multi_edit import MAX_EDIT_FILE_BYTES
from nexo.redaction import redact_sensitive_text
from nexo.test_evidence_history import ValidationHistory
from nexo.tool_schemas import tool_spec_to_definition
from nexo.tools import AgentToolRegistry
from tests.test_file_mutation_workspace_fences import Env
from tests.test_filesystem_services import _resolver


def test_apply_all_hunks_with_one_replace_and_preserve_crlf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ACCEPT_EDITS)
    path = tmp_path / "working" / "values.txt"
    original = b"red\r\nred\r\nlast"
    path.write_bytes(original)
    calls: list[str] = []
    commit = GuardedParent._commit_replace

    def track(guard: GuardedParent, temp_name: str, *, exist_ok: bool) -> None:
        calls.append(temp_name)
        assert path.read_bytes() == original
        commit(guard, temp_name, exist_ok=exist_ok)

    monkeypatch.setattr(GuardedParent, "_commit_replace", track)
    result = FileMutationService(resolver).multi_edit_file(
        path,
        [{"search": "red", "replace": "blue", "occurrence": 2}, {"search": "\nlast", "replace": "\nend"}],
        sha256(original).hexdigest(),
    )
    assert result.ok
    assert len(calls) == 1
    assert path.read_bytes() == b"red\r\nblue\r\nend"
    assert result.artifacts["sha256"] == sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    ("original", "edits", "reason"),
    [
        (b"red red", [{"search": "red", "replace": "tan"}], "file_edit_conflict"),
        (
            b"red blue",
            [{"search": "red", "replace": "a"}, {"search": "red blue", "replace": "b"}],
            "file_edit_conflict",
        ),
        (b"red blue", [{"search": "red", "replace": "a"}, {"search": "absent", "replace": "b"}], "file_edit_conflict"),
        (b"red\x00blue", [{"search": "red", "replace": "a"}], "invalid_file_edit"),
        (b"red", [{"search": "red", "replace": "a", "occurrence": True}], "invalid_file_edit"),
    ],
)
def test_invalid_transaction_never_changes_any_hunk(
    tmp_path: Path, original: bytes, edits: list[object], reason: str
) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ACCEPT_EDITS)
    path = tmp_path / "working" / "values.txt"
    path.write_bytes(original)
    result = FileMutationService(resolver).multi_edit_file(path, edits, sha256(original).hexdigest())
    assert result.artifacts["blocked_reason"] == reason
    assert path.read_bytes() == original


def test_digest_prefix_and_stale_full_digest_are_rejected(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ACCEPT_EDITS)
    path = tmp_path / "working" / "values.txt"
    path.write_bytes(b"red")
    service = FileMutationService(resolver)
    edits: list[object] = [{"search": "red", "replace": "tan"}]
    correct = sha256(b"red").hexdigest()
    same_prefix = correct[:-1] + ("0" if correct[-1] != "0" else "1")
    assert service.multi_edit_file(path, edits, correct[:12]).artifacts["blocked_reason"] == "invalid_file_edit"
    assert service.multi_edit_file(path, edits, same_prefix).artifacts["blocked_reason"] == "file_edit_conflict"
    assert path.read_bytes() == b"red"


def test_file_size_limit_never_changes_the_target(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ACCEPT_EDITS)
    path = tmp_path / "working" / "values.txt"
    original = b"z" * (MAX_EDIT_FILE_BYTES + 1)
    path.write_bytes(original)
    with pytest.raises(OSError, match="archivo demasiado grande"):
        FileMutationService(resolver).multi_edit_file(
            path, [{"search": "z", "replace": "y"}], sha256(original).hexdigest()
        )
    assert path.read_bytes() == original


@pytest.mark.parametrize("cancel", [False, True])
def test_conflict_or_cancel_during_final_check_discards_the_staged_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ACCEPT_EDITS)
    path = tmp_path / "working" / "values.txt"
    path.write_bytes(b"red")
    event = Event()
    revalidate = resolver.revalidate

    def interrupt(resolved: ResolvedFilesystemPath) -> None:
        if cancel:
            event.set()
        else:
            path.write_bytes(b"new")
        revalidate(resolved)

    monkeypatch.setattr(resolver, "revalidate", interrupt)
    service = FileMutationService(resolver)
    edits: list[object] = [{"search": "red", "replace": "tan"}]
    with cancellation_scope(event):
        if cancel:
            with pytest.raises(OperationCancelled):
                service.multi_edit_file(path, edits, sha256(b"red").hexdigest())
        else:
            result = service.multi_edit_file(path, edits, sha256(b"red").hexdigest())
            assert result.artifacts["blocked_reason"] == "file_edit_conflict"
    assert path.read_bytes() == (b"red" if cancel else b"new")
    assert list(path.parent.iterdir()) == [path]


def test_critical_file_keeps_strict_confirmation_in_accept_edits(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ACCEPT_EDITS)
    path = tmp_path / "working" / ".github" / "workflows" / "ci.yml"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"original")
    pending = FileMutationService(resolver).multi_edit_file(
        path, [{"search": "original", "replace": "update"}], sha256(b"original").hexdigest()
    )
    assert pending.requires_approval and pending.strict
    assert path.read_bytes() == b"original"


def test_native_multi_edit_schema_limits_visibility_and_has_no_approval_argument() -> None:
    uninitialized = AgentToolRegistry.__new__(AgentToolRegistry)
    spec = uninitialized._build_specs()["multi_edit_file"]
    assert tool_spec_to_definition(spec, mode="EXPLORE") is None
    assert tool_spec_to_definition(spec, mode="BUILD", http_only_filter=True) is None
    schema = tool_spec_to_definition(spec, mode="BUILD")
    assert schema is not None
    assert set(schema.parameters["properties"]) == {"path", "edits", "expected_sha256"}
    assert schema.parameters["properties"]["edits"]["items"]["required"] == ["search", "replace"]


def test_explicit_read_anchors_match_crlf_bytes_and_allow_a_followup_edit(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    original = b"first\r\nsecond\r\nthird\r\n"
    env.target.write_bytes(original)
    ordinary = env.registry.read_file(str(env.target), start_line=2, end_line=2)
    assert "    2: second" in ordinary.output
    assert "expected_sha256" not in ordinary.artifacts
    anchored = env.registry.read_file(str(env.target), start_line=2, end_line=2, anchors=True)
    assert anchored.artifacts["expected_sha256"] == sha256(original).hexdigest()
    assert "    2|" in anchored.output and ": second" in anchored.output
    digest_line = redact_sensitive_text(anchored.output).splitlines()[0]
    digest = "".join(digest_line.removesuffix("]").split(": ")[1].split())
    assert digest == sha256(original).hexdigest()
    result = env.registry.execute(
        "multi_edit_file",
        _source="turn_tool_loop",
        path=str(env.target),
        edits=[{"search": "second", "replace": "changed"}],
        expected_sha256=digest,
    )
    assert result.ok
    assert env.target.read_bytes() == b"first\r\nchanged\r\nthird\r\n"


def test_content_search_context_symbol_and_opt_in_anchors(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    file = env.working / "sample.py"
    file.write_bytes(b"def example():\r\n    a = 1\r\n    return a  # a_unique_keyword\r\n")
    filters = {"extensions": [".py"]}
    args = {"query": "a_unique_keyword", "mode": "content", "roots": [str(env.working)], "filters": filters}
    ordinary = env.registry.execute("search_files", **args)
    [hit] = ordinary.artifacts["results"]
    assert "context" not in hit and "symbol" not in hit
    contextual = env.registry.execute("search_files", **args, context=1, anchors=True)
    [hit] = contextual.artifacts["results"]
    assert hit["symbol"] == "example"
    assert hit["matched_line"] == 3
    assert hit["expected_sha256"] == sha256(file.read_bytes()).hexdigest()
    assert "    2|" in hit["context"] and "a_unique_keyword" in hit["context"]
    assert "    1|" not in hit["context"]
    assert "Simbolo: example" in contextual.output


def test_context_zero_without_supported_symbol_and_binary_read(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    (env.working / "notes.txt").write_bytes(b"before\nneedle\nafter\n")
    result = env.registry.search_files("needle", mode="content", roots=[str(env.working)], context=0)
    [hit] = result.artifacts["results"]
    assert hit["context"] == "    2: needle"
    assert "symbol" not in hit and "expected_sha256" not in hit

    for invalid in (-1, 11, True):
        with pytest.raises(ValueError, match="context"):
            env.registry.search_files("needle", mode="content", roots=[str(env.working)], context=invalid)
    binary = env.working / "binary.bin"
    binary.write_bytes(b"\x00invalid\xff")
    result = env.registry.read_file(str(binary), anchors=True)
    assert "expected_sha256" not in result.artifacts


def test_validation_evidence_preceding_an_edit_is_stale_after_the_edit() -> None:
    issued = ValidationHistory().advance("run_tests", "tests-before", "completed", {"returncode": 0})
    blocked = issued.advance("multi_edit_file", "edit", "blocked", {})
    assert blocked.revision == issued.revision
    edited = issued.advance("multi_edit_file", "edit", "completed", {})
    assert edited.runs[0].revision < edited.revision
