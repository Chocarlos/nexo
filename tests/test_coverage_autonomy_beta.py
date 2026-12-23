from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from nexo import beta_readiness
from nexo.autonomy import (
    AgentMission,
    AutonomyLevel,
    MissionController,
    MissionStatus,
    MissionStep,
    _mission_from_payload,
)
from nexo.beta_readiness import (
    FAIL,
    PASS,
    _desktop_check,
    _desktop_signing_readiness_detail,
    _fallback_source_package_data_patterns,
    _installed_packaging_check,
    _package_data_patterns_include,
    _parse_inline_toml_string_array,
    _source_package_data_patterns,
)


def _mission() -> AgentMission:
    return AgentMission.create(
        objective="revisa archivos y ejecuta pruebas",
        original_user_input="revisa archivos y ejecuta pruebas",
    )


def test_autonomy_deserializes_transitions_and_logs_noncanonical_state(tmp_path: Path) -> None:
    assert MissionStep.from_dict({"name": "leer", "status": "done", "detail": "ok"}).detail == "ok"
    controller = MissionController(data_dir=tmp_path, activity_logger=mock.Mock())
    mission = replace(_mission(), status="estado-externo")

    with mock.patch("nexo.autonomy.can_transition_unified", side_effect=ValueError("desconocido")):
        transitioned = mission.transition(MissionStatus.PLANNING, reason="recuperado")

    controller._event(transitioned, "transitioned", {"safe": True})
    assert transitioned.decisions[-1].reason == "recuperado"
    controller.activity_logger.info.assert_called_once()


def test_autonomy_syncs_runtime_evidence_and_pending_approval(tmp_path: Path) -> None:
    observation = SimpleNamespace(
        action_type="read_file",
        paths=("chatbot/a.py",),
        status="ok",
        action_id="a1",
        summary="leido",
        output_excerpt="contenido",
    )
    test_observation = SimpleNamespace(
        action_type="run_tests",
        paths=(),
        status="ok",
        action_id="a2",
        summary="pytest: ok",
        output_excerpt="2 passed",
    )
    linked = SimpleNamespace(
        job_id="job-1",
        status="awaiting_approval",
        requires_approval=True,
        blocked_reason="confirma patch",
        updated_at="2026-01-02T00:00:00Z",
        artifacts={"mission_id": "mission-1", "pending_action": {"risk_class": "FILE_WRITE"}},
    )
    older = SimpleNamespace(**{**vars(linked), "updated_at": "2026-01-01T00:00:00Z"})
    runtime = SimpleNamespace(list_jobs=lambda: [older, linked], active_job_id="")
    controller = MissionController(data_dir=tmp_path, runtime=runtime)
    mission = replace(_mission(), mission_id="mission-1", files_read=("chatbot/a.py",))
    memory = SimpleNamespace(observations=(observation, test_observation))
    evaluation = SimpleNamespace(status="completed", confidence=0.91)

    with (
        mock.patch("nexo.autonomy.memory_from_job", return_value=memory),
        mock.patch("nexo.autonomy.modified_paths_from_memory", return_value=("chatbot/b.py",)),
        mock.patch("nexo.autonomy.EvidenceObjectiveEvaluator.evaluate_job", return_value=evaluation),
        mock.patch("nexo.autonomy.update_todos_for_job", return_value=mission.todos),
    ):
        synced = controller._sync_from_runtime(mission)

    assert synced.files_read == ("chatbot/a.py",)
    assert synced.files_modified == ("chatbot/b.py",)
    assert synced.tests_run == ("pytest: ok",)
    assert [call.name for call in synced.tool_calls] == ["read_file", "run_tests"]
    assert synced.approvals_required[-1].risk == "FILE_WRITE"
    assert synced.objective_completed is True
    assert synced.final_confidence == pytest.approx(0.91)


def test_autonomy_runtime_lookup_fallbacks_and_absence(tmp_path: Path) -> None:
    mission = _mission()
    assert MissionController(data_dir=tmp_path)._sync_from_runtime(mission) is mission

    no_list = MissionController(data_dir=tmp_path / "no-list", runtime=object())
    assert no_list._linked_runtime_job(mission.mission_id) is None

    runtime = SimpleNamespace(list_jobs=lambda: [], active_job_id="active", get_job=lambda _job_id: mission)
    assert MissionController(data_dir=tmp_path / "active", runtime=runtime)._linked_runtime_job("missing") is mission

    runtime.get_job = mock.Mock(side_effect=FileNotFoundError)
    assert MissionController(data_dir=tmp_path / "gone", runtime=runtime)._linked_runtime_job("missing") is None


def test_autonomy_degrades_when_runtime_has_no_link_and_storage_is_corrupt(tmp_path: Path) -> None:
    mission = _mission()
    runtime = SimpleNamespace(list_jobs=lambda: [], active_job_id="")
    controller = MissionController(data_dir=tmp_path, runtime=runtime)

    assert controller._sync_from_runtime(mission) is mission
    assert controller._run_internal_read_only(mission).startswith("Mision creada")
    (controller.missions_dir / "mission_corrupt.json").write_text("{", encoding="utf-8")
    assert controller.last_incomplete() is None


def test_autonomy_preserves_progress_on_noncanonical_but_known_transition(caplog: pytest.LogCaptureFixture) -> None:
    mission = replace(_mission(), status=MissionStatus.CREATED.value)
    with mock.patch("nexo.autonomy.can_transition_unified", return_value=False):
        transitioned = mission.transition(MissionStatus.COMPLETED)

    assert transitioned.status == MissionStatus.COMPLETED.value
    assert "no canónica" in caplog.text


def test_autonomy_recovers_latest_incomplete_and_skips_corrupt_payload(tmp_path: Path) -> None:
    controller = MissionController(data_dir=tmp_path)
    corrupt = controller.missions_dir / "mission_3.json"
    corrupt.write_text("{", encoding="utf-8")
    terminal = controller.missions_dir / "mission_2.json"
    terminal.write_text(json.dumps({"mission_id": "mission_2", "status": "completed"}), encoding="utf-8")
    pending = controller.missions_dir / "mission_1.json"
    pending.write_text(
        json.dumps(
            {
                "mission_id": "mission_1",
                "objective": "continuar",
                "original_user_input": "continuar",
                "status": "planning",
                "steps": [{"name": "leer"}, "ignorado"],
                "todos": [],
                "final_confidence": 0.4,
            }
        ),
        encoding="utf-8",
    )
    corrupt.touch()

    recovered = controller.last_incomplete()

    assert recovered is not None
    assert recovered.mission_id == "mission_1"
    assert recovered.steps[0].name == "leer"


def test_autonomy_records_path_approval_failure_and_assisted_render(tmp_path: Path) -> None:
    controller = MissionController(data_dir=tmp_path)
    result = SimpleNamespace(
        name="write_file",
        status="blocked",
        artifacts={"path": "chatbot/a.py", "command": "python scripts/test_clean.py", "risk_class": "FILE_WRITE"},
        requires_approval=True,
        blocked_reason="requiere confirmacion",
    )

    recorded = controller._record_tool_result(_mission(), result)

    assert recorded.files_read == ("chatbot/a.py",)
    assert recorded.tests_run == ("python scripts/test_clean.py",)
    assert recorded.blocked_reason == "requiere confirmacion"
    assert recorded.approvals_required[-1].action == "write_file"
    assisted = replace(recorded, autonomy_level=AutonomyLevel.ASSISTED.value)
    assert controller._render_response(assisted, "respuesta") == "respuesta"
    assert "Mision autonoma iniciada" in controller._render_response(recorded, "respuesta")


def test_mission_payload_defaults_are_stable() -> None:
    mission = _mission_from_payload({"mission_id": "m", "objective": "o", "original_user_input": "o"})

    assert mission.status == MissionStatus.CREATED.value
    assert mission.autonomy_level == AutonomyLevel.SAFE_AUTO.value
    assert mission.final_confidence == 0.0


def test_package_data_fallback_parser_handles_sections_comments_and_invalid_arrays() -> None:
    text = """
    [project]
    name = "nexo-agent"

    [tool.setuptools.package-data]
    nexo = ["defaults/*.yaml", "*.json"] # comentario
    nexo.extra = ["fixtures/*.txt"]

    [tool.other]
    ignored = ["*"]
    """

    parsed = _fallback_source_package_data_patterns(text)

    assert parsed == {
        "nexo": ("defaults/*.yaml", "*.json"),
        "nexo.extra": ("fixtures/*.txt",),
    }
    assert _parse_inline_toml_string_array("not-an-array") == ()
    assert _parse_inline_toml_string_array("['a', '', \"b\"]") == ("a", "b")
    assert _package_data_patterns_include("nexo/defaults/models.yaml", parsed)
    assert not _package_data_patterns_include("other/defaults/models.yaml", parsed)


def test_source_package_parser_handles_bad_toml_and_python310_fallback() -> None:
    if beta_readiness.tomllib is not None:
        assert _source_package_data_patterns("[invalid") == {}
    with mock.patch("nexo.beta_readiness.tomllib", None):
        assert _source_package_data_patterns('[tool.setuptools.package-data]\nnexo = ["*.json"]') == {
            "nexo": ("*.json",)
        }


@pytest.mark.parametrize(
    ("distribution", "detail"),
    [
        (SimpleNamespace(entry_points=(), files=()), "entrypoint"),
        (
            SimpleNamespace(
                entry_points=(SimpleNamespace(group="console_scripts", name="nexo", value="main:main"),),
                files=None,
            ),
            "RECORD/files",
        ),
    ],
)
def test_installed_packaging_rejects_incomplete_metadata(distribution: object, detail: str) -> None:
    with mock.patch("nexo.beta_readiness.importlib.metadata.distribution", return_value=distribution):
        check = _installed_packaging_check()

    assert check.status == FAIL
    assert detail in (check.detail or check.message)


def test_installed_packaging_reports_absent_distribution() -> None:
    with mock.patch(
        "nexo.beta_readiness.importlib.metadata.distribution",
        side_effect=beta_readiness.importlib.metadata.PackageNotFoundError,
    ):
        assert _installed_packaging_check().status == FAIL


def _write_valid_desktop_tree(root: Path) -> None:
    desktop = root / "desktop"
    required = (
        "package-lock.json",
        "assets/brand/nexo-mark.svg",
        "assets/brand/generated/manifest.json",
        "assets/brand/generated/nexo.ico",
        "assets/brand/generated/nexo.icns",
        "assets/brand/generated/nexo.png",
        "assets/brand/generated/linux/512x512.png",
        "src/main/main.ts",
        "src/main/sidecar.ts",
        "src/main/spawnConfig.ts",
        "src/preload/preload.ts",
        "src/renderer/App.tsx",
        "src/renderer/screens/DiagnosticsScreen.tsx",
        "resources/bin/linux/nexo-bridge",
    )
    for rel in required:
        target = desktop / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture", encoding="utf-8")
    package_tokens = (
        '"build:sidecar"',
        '"brand:generate"',
        '"dist"',
        '"dist:dir"',
        '"dist:dev"',
        '"dist:dir:dev"',
        '"signing:readiness"',
        '"verify:signatures"',
        "--require-signed",
        "--unsigned-dev",
    )
    (desktop / "package.json").write_text("\n".join(package_tokens), encoding="utf-8")
    builder_tokens = (
        "buildResources: assets/brand/generated",
        "icon: nexo.ico",
        "icon: nexo.icns",
        "icon: linux",
        "forceCodeSigning: true",
        "signAndEditExecutable: true",
        "- .dll",
        "- .node",
        "signingHashAlgorithms:",
        "rfc3161TimeStampServer: https://timestamp.invalid",
    )
    (desktop / "electron-builder.yml").write_text("\n".join(builder_tokens), encoding="utf-8")
    scripts = root / "scripts"
    scripts.mkdir()
    for name in ("build_desktop_sidecar.py", "desktop_signing.py", "generate_desktop_brand.py"):
        (scripts / name).write_text("fixture", encoding="utf-8")
    (scripts / "build_desktop_dist.py").write_text(
        "release-dev release_artifacts sign_windows_files assert_signing_ready generate_brand_assets",
        encoding="utf-8",
    )


def test_desktop_check_covers_missing_scripts_and_hardened_content(tmp_path: Path) -> None:
    _write_valid_desktop_tree(tmp_path)
    sidecar_script = tmp_path / "scripts" / "build_desktop_sidecar.py"
    sidecar_script.unlink()
    assert "scripts Desktop" in _desktop_check(tmp_path).message
    sidecar_script.write_text("fixture", encoding="utf-8")

    dist = tmp_path / "scripts" / "build_desktop_dist.py"
    dist.write_text("release-dev", encoding="utf-8")
    assert "wrapper Desktop" in _desktop_check(tmp_path).message
    dist.write_text(
        "release-dev release_artifacts sign_windows_files assert_signing_ready generate_brand_assets",
        encoding="utf-8",
    )

    package = tmp_path / "desktop" / "package.json"
    package.write_text('"build:sidecar"', encoding="utf-8")
    assert "scripts de build" in _desktop_check(tmp_path).message


def test_desktop_check_rejects_timestamp_and_disabled_signing_then_passes_linux(tmp_path: Path) -> None:
    _write_valid_desktop_tree(tmp_path)
    builder = tmp_path / "desktop" / "electron-builder.yml"
    valid = builder.read_text(encoding="utf-8")
    builder.write_text(valid.replace("rfc3161TimeStampServer: https://timestamp.invalid", ""), encoding="utf-8")
    assert _desktop_check(tmp_path).detail == "timestamp server"

    builder.write_text(valid + "\nforceCodeSigning: false", encoding="utf-8")
    assert "desactivada" in _desktop_check(tmp_path).message

    builder.write_text(valid, encoding="utf-8")
    with mock.patch("nexo.beta_readiness.sys.platform", "linux"):
        assert _desktop_check(tmp_path).status == PASS


@pytest.mark.parametrize(
    ("completed", "expected"),
    [
        (subprocess.CompletedProcess([], 0, stdout="listo", stderr=""), "signing readiness OK: listo"),
        (subprocess.CompletedProcess([], 1, stdout="no listo", stderr=""), "signing readiness no listo: no listo"),
        (subprocess.CompletedProcess([], 0, stdout="", stderr=""), ""),
    ],
)
def test_desktop_signing_readiness_detail_reports_process_outcome(
    completed: subprocess.CompletedProcess[str], expected: str
) -> None:
    with mock.patch("nexo.beta_readiness.subprocess.run", return_value=completed):
        assert _desktop_signing_readiness_detail(Path("verifier.py")) == expected


def test_desktop_signing_readiness_detail_contains_launch_errors() -> None:
    with mock.patch("nexo.beta_readiness.subprocess.run", side_effect=OSError("sin ejecutable")):
        assert "sin ejecutable" in _desktop_signing_readiness_detail(Path("missing.py"))
