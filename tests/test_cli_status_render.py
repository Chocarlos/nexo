"""Render de `nexo status` legible e identidad de conversacion."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from nexo.cli_status import render_status_text, status_identity
from nexo.terminal_theme import DARK, ansi_fg, strip_ansi

PAYLOAD = {
    "active_job_id": "job-1",
    "active_objective": "Auditar runtime",
    "active_status": "running",
    "active_phase": "execute",
    "progress_percent": 65,
    "next_action": "Validar patches",
    "running_count": 1,
    "queued_count": 2,
    "blocked_count": 1,
    "completed_count": 7,
    "pending_approvals_count": 0,
    "last_error": "",
    "dashboard_url_hint": "http://127.0.0.1:7654/dashboard",
    "dashboard_url_hint_status": "unverified",
}

MODEL_RUNTIME = {
    "active": {"alias": "qwen2.5", "provider": "ollama"},
    "selection": {"mode": "auto"},
}


def test_status_text_muestra_la_conversacion_y_la_carpeta_que_describe() -> None:
    payload = {**PAYLOAD, "conversation_id": "cli-default", "workspace": "C:/datos/scratch"}
    lines = render_status_text(payload).splitlines()
    assert lines[0] == "Nexo Status"
    assert lines[1] == "Conversacion: cli-default (C:/datos/scratch)"
    assert lines[2] == "Misiones"


def test_status_text_sin_conversacion_no_inventa_identidad() -> None:
    lines = render_status_text(PAYLOAD).splitlines()
    assert "Conversacion:" not in "\n".join(lines)
    assert lines[1] == "Misiones"


def test_status_identity_lee_conversacion_y_carpeta_del_engine() -> None:
    engine = SimpleNamespace(
        conversation_scope=SimpleNamespace(conversation_id="cli-default"),
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=Path("/x/y"))),
    )
    assert status_identity(engine) == {"conversation_id": "cli-default", "workspace": str(Path("/x/y"))}


def test_status_identity_sin_datos_devuelve_none() -> None:
    assert status_identity(object()) == {"conversation_id": None, "workspace": None}


def test_status_text_plano_contiene_secciones() -> None:
    rendered = render_status_text(PAYLOAD, model_runtime=MODEL_RUNTIME)
    assert rendered.splitlines()[0] == "Nexo Status"
    assert "activas=1 en_cola=2 bloqueadas=1 completadas=7" in rendered
    assert "pendientes=0" in rendered
    assert "objetivo: Auditar runtime" in rendered
    assert "estado=running fase=execute progreso=65%" in rendered
    assert "siguiente: Validar patches" in rendered
    assert "qwen2.5 (ollama, auto)" in rendered
    assert "Dashboard: http://127.0.0.1:7654/dashboard (unverified)" in rendered
    assert "\x1b" not in rendered


def test_status_text_color_no_cambia_contenido() -> None:
    plain = render_status_text(PAYLOAD, model_runtime=MODEL_RUNTIME)
    colored = render_status_text(PAYLOAD, model_runtime=MODEL_RUNTIME, color=True)
    assert strip_ansi(colored) == plain
    assert f"{ansi_fg(DARK.accent)}\x1b[1mNexo Status" in colored
    assert f"{ansi_fg(DARK.ok)}0" in colored  # pendientes=0 en ok
    assert f"{ansi_fg(DARK.accent)}qwen2.5 (ollama, auto)" in colored


def test_status_text_aprobaciones_pendientes_en_warn() -> None:
    payload = {**PAYLOAD, "pending_approvals_count": 2}
    colored = render_status_text(payload, color=True)
    assert f"{ansi_fg(DARK.warn)}2" in colored


def test_status_text_error_en_bad_y_sin_mision_activa() -> None:
    payload = {
        "active_job_id": "",
        "running_count": 0,
        "queued_count": 0,
        "blocked_count": 0,
        "completed_count": 0,
        "pending_approvals_count": 0,
        "last_error": "tick fallo: TimeoutError",
    }
    rendered = render_status_text(payload)
    assert "Mision activa" not in rendered
    assert "Ultimo error: tick fallo: TimeoutError" in rendered
    colored = render_status_text(payload, color=True)
    assert f"{ansi_fg(DARK.bad)}Ultimo error" in colored


def test_status_text_tolerante_a_campos_ausentes() -> None:
    rendered = render_status_text({})
    assert rendered.splitlines()[0] == "Nexo Status"
    assert "Misiones" in rendered
    assert "Modelo" not in rendered  # sin model_runtime no hay seccion modelo
