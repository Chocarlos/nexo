"""Salida CLI semantica: doctor, licencia, ayuda y errores usan el tema Nexo.

Contratos:
- ``color=False`` (default de los renderers) produce el MISMO texto plano de
  siempre: los consumidores no-CLI (overlay TUI, handler bridge, comando de
  chat /license) no reciben ANSI.
- La CLI solo pasa ``color=True`` con TTY y sin NO_COLOR/NEXO_NO_ANSI.
- strip_ansi(render(color=True)) == render(color=False): el color nunca
  cambia el contenido.
"""

from __future__ import annotations

import pytest

from nexo.doctor import FAIL, OK, WARN, DoctorCheck, DoctorReport
from nexo.terminal_theme import DARK, ansi_fg, strip_ansi

CHECKS = (
    DoctorCheck(name="python", status=OK, message="Python disponible."),
    DoctorCheck(name="ollama", status=WARN, message="Ollama no responde.", detail="timeout"),
    DoctorCheck(name="git", status=FAIL, message="Git no disponible."),
    DoctorCheck(name="embeddings", status=WARN, message="Modelo de embeddings sin descargar.", optional=True),
)


def _report() -> DoctorReport:
    return DoctorReport(checks=CHECKS)


def test_doctor_render_plano_es_el_formato_legacy() -> None:
    rendered = _report().render()
    assert rendered.splitlines()[0] == "Nexo Doctor"
    assert "[OK] Python disponible." in rendered
    assert "[!] Ollama no responde." in rendered
    assert "    timeout" in rendered
    assert "[x] Git no disponible." in rendered
    assert "[-] Modelo de embeddings sin descargar." in rendered
    assert "Resumen: ok=1, opcional=1, warn=1, fail=1" in rendered
    assert "\x1b" not in rendered


def test_doctor_render_color_no_cambia_contenido() -> None:
    plain = _report().render()
    colored = _report().render(color=True)
    assert strip_ansi(colored) == plain
    assert f"{ansi_fg(DARK.ok)}\x1b[1m[OK]" in colored
    assert f"{ansi_fg(DARK.warn)}\x1b[1m[!]" in colored
    assert f"{ansi_fg(DARK.bad)}\x1b[1m[x]" in colored
    assert "FAIL" in colored


def test_license_status_color_no_cambia_contenido() -> None:
    from nexo.commands.license_commands import render_license_status

    snapshot = {
        "status": "active",
        "license_type": "offline",
        "effective_edition": "professional",
        "local_first": True,
        "entitlements": {"features": {"missions": True}, "limits": {"jobs": 3}},
        "messages": ["todo ok"],
    }
    plain = render_license_status(snapshot)
    colored = render_license_status(snapshot, color=True)
    assert strip_ansi(colored) == plain
    assert "- Estado: active" in plain
    assert f"{ansi_fg(DARK.accent)}\x1b[1mLicencia local\x1b[0m" in colored


def test_activation_request_color_no_cambia_contenido() -> None:
    from nexo.commands.license_commands import render_activation_request

    payload = {"schema": "nexo-license", "version": 1, "installation_id_sha256": "abc", "binding_field": "fingerprint"}
    plain = render_activation_request(payload)
    colored = render_activation_request(payload, color=True)
    assert strip_ansi(colored) == plain
    assert "- Fingerprint: abc" in plain
    assert ansi_fg(DARK.accent) in colored


def test_doctor_progress_plano_y_coloreado(capsys: pytest.CaptureFixture[str]) -> None:
    from nexo.cli import _print_doctor_progress

    _print_doctor_progress(CHECKS[0], color=False)
    assert capsys.readouterr().err == "  [OK] python\n"

    _print_doctor_progress(CHECKS[2], color=True)
    err = capsys.readouterr().err
    assert f"{ansi_fg(DARK.bad)}\x1b[1m[FAIL]" in err
    assert strip_ansi(err) == "  [FAIL] git\n"


def test_print_cli_help_plano_sin_tty(capsys: pytest.CaptureFixture[str]) -> None:
    from nexo.cli import _cli_help_text, _print_cli_help

    _print_cli_help()
    out = capsys.readouterr().out
    assert out == _cli_help_text() + "\n"
    assert "\x1b" not in out


def test_print_cli_help_color_mantiene_contenido(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from nexo.cli import _cli_help_text, _print_cli_help

    monkeypatch.setattr("nexo.cli._cli_color", lambda *args, **kwargs: True)
    _print_cli_help()
    out = capsys.readouterr().out
    assert strip_ansi(out) == _cli_help_text() + "\n"
    assert ansi_fg(DARK.accent) in out


def test_usage_error_colorea_mensaje_y_sale_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from nexo.cli import _cli_usage_error

    monkeypatch.setattr("nexo.cli._cli_color", lambda *args, **kwargs: True)
    with pytest.raises(SystemExit) as excinfo:
        _cli_usage_error("Comando desconocido: xyz.", "Uso: nexo --help")
    assert excinfo.value.code == 2
    out = capsys.readouterr().out
    assert f"{ansi_fg(DARK.bad)}" in out
    assert strip_ansi(out).splitlines() == ["Comando desconocido: xyz.", "Uso: nexo --help"]


def test_cli_color_respeta_no_color_y_legacy(monkeypatch: pytest.MonkeyPatch) -> None:
    from nexo.cli import _cli_color

    monkeypatch.delenv("NEXO_NO_ANSI", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert _cli_color() is False  # bajo pytest stdout no es TTY
    monkeypatch.setenv("NO_COLOR", "1")
    assert _cli_color() is False
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("NEXO_NO_ANSI", "1")
    assert _cli_color() is False
