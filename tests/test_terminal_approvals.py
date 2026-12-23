"""Nucleo puro de las aprobaciones de la TUI por el bridge (A2a)."""

from __future__ import annotations

import pytest

from nexo.terminal.approvals import (
    STATUS_PENDING,
    STATUS_SENDING,
    ApprovalTracker,
    NotActionable,
    TokenMismatch,
    decision_request,
    from_event,
    from_inbox,
    job_key,
    list_request,
    open_request,
)

CONV = "cli-default"


def _event(**overrides: object) -> dict[str, object]:
    event: dict[str, object] = {
        "type": "approval",
        "conversation_id": CONV,
        "turn_id": "t3",
        "job_id": "job-1",
        "kind": "patch",
        "summary": "Aplicar diff a src/x.py",
        "confirm_strict": False,
        "files": ["src/x.py"],
        "diff": "@@ -1 +1 @@\n-a\n+b",
        "risk_level": "medium",
        "risk_reason": "escritura en el workspace",
    }
    event.update(overrides)
    return event


def _row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": "jobs:abc",
        "source": "jobs",
        "kind": "patch",
        "summary": "Aplicar diff a src/x.py",
        "risk": "medium",
        "created_at": "2026-11-04T12:00:00+00:00",
        "project_id": "p1",
        "session_id": CONV,
        "job_id": "job-1",
    }
    row.update(overrides)
    return row


def test_evento_de_job_es_decidible_y_solo_muestra_el_token_si_es_estricto() -> None:
    plain = from_event(_event())
    assert plain.key == job_key(CONV, "job-1") and plain.decidable
    assert plain.confirm_strict is False and plain.confirmation_token == ""
    assert (plain.files, plain.risk_level) == (("src/x.py",), "medium")
    # El token del evento es solo para mostrar; sin confirm_strict no se conserva.
    assert from_event(_event(confirmation_token="no-aplica")).confirmation_token == ""
    strict = from_event(_event(confirm_strict=True, confirmation_token="git push"))
    assert strict.confirm_strict and strict.confirmation_token == "git push"


def test_fila_de_bandeja_de_jobs_converge_con_el_evento_vivo() -> None:
    tracker = ApprovalTracker()
    live = tracker.apply_event(_event())
    delta = tracker.apply_list([_row()])
    assert delta.added == () and len(tracker) == 1
    merged = tracker.get(live.key)
    assert merged is not None
    assert merged.inbox_id == "jobs:abc" and merged.in_inbox and merged.turn_id == "t3"
    assert merged.summary == "Aplicar diff a src/x.py" and merged.decidable


def test_dos_pendientes_distintos_no_se_cruzan() -> None:
    tracker = ApprovalTracker()
    tracker.apply_event(_event(job_id="job-1", turn_id="t1"))
    tracker.apply_event(_event(job_id="job-2", turn_id="t2"))
    other_conversation = tracker.apply_event(_event(conversation_id="otra", job_id="job-1", turn_id="t9"))
    assert len(tracker) == 3
    assert other_conversation.key != job_key(CONV, "job-1")
    first = tracker.get(job_key(CONV, "job-1"))
    assert first is not None and first.turn_id == "t1"


def test_la_bandeja_es_autoridad_de_lo_que_sigue_pendiente() -> None:
    tracker = ApprovalTracker()
    tracker.apply_list([_row(), _row(id="jobs:def", job_id="job-2")])
    assert len(tracker) == 2
    delta = tracker.apply_list([_row()])
    assert delta.removed == (job_key(CONV, "job-2"),) and len(tracker) == 1
    # Un pendiente solo vivo (aun sin fila de bandeja) no se descarta por no estar en la lista.
    tracker.apply_event(_event(job_id="job-9", turn_id="t9"))
    assert tracker.apply_list([_row()]).removed == ()
    assert tracker.get(job_key(CONV, "job-9")) is not None


def test_una_decision_enviada_se_retira_cuando_la_bandeja_ya_no_la_lista() -> None:
    tracker = ApprovalTracker()
    live = tracker.apply_event(_event())
    tracker.mark_sending(live.key)
    assert tracker.get(live.key).status == STATUS_SENDING  # type: ignore[union-attr]
    assert tracker.apply_list([]).removed == (live.key,)
    assert len(tracker) == 0


def test_si_la_bandeja_aun_la_lista_vuelve_a_poder_decidirse() -> None:
    tracker = ApprovalTracker()
    tracker.apply_list([_row()])
    key = job_key(CONV, "job-1")
    tracker.mark_sending(key)
    tracker.apply_list([_row()])
    assert tracker.reset_sending() == (key,)
    assert tracker.get(key).status == STATUS_PENDING  # type: ignore[union-attr]


def test_un_approval_nuevo_tras_la_decision_rearma_el_pendiente() -> None:
    tracker = ApprovalTracker()
    live = tracker.apply_event(_event())
    tracker.mark_sending(live.key)
    again = tracker.apply_event(_event(turn_id="t4", summary="Siguiente accion"))
    assert again.status == STATUS_PENDING and again.turn_id == "t4" and again.summary == "Siguiente accion"


def test_job_recuperado_necesita_abrirse_antes_de_decidir() -> None:
    tracker = ApprovalTracker()
    tracker.apply_list([_row()])
    item = tracker.get(job_key(CONV, "job-1"))
    assert item is not None and item.needs_open and not item.decidable
    with pytest.raises(NotActionable):
        decision_request(item, approve=True)
    assert open_request(item, active_conversation_id=CONV) == (
        "approval.action",
        {"conversation_id": CONV, "operation": "open", "approval_id": "jobs:abc"},
    )
    opened = tracker.apply_event(_event(turn_id="recovery:1234"))
    assert opened.decidable and not opened.needs_open
    assert decision_request(opened, approve=False)[1]["turn_id"] == "recovery:1234"


def test_aprobar_job_envia_la_identidad_original_y_nunca_el_token_esperado() -> None:
    item = from_event(_event())
    assert decision_request(item, approve=True) == (
        "approve",
        {"conversation_id": CONV, "turn_id": "t3", "job_id": "job-1"},
    )
    assert decision_request(item, approve=False) == (
        "reject",
        {"conversation_id": CONV, "turn_id": "t3", "job_id": "job-1"},
    )


def test_confirmacion_estricta_exige_que_el_humano_la_teclee() -> None:
    item = from_event(_event(confirm_strict=True, confirmation_token="git push origin"))
    for wrong in ("", "git push", "otra cosa"):
        with pytest.raises(TokenMismatch):
            decision_request(item, approve=True, typed_token=wrong)
    request_type, fields = decision_request(item, approve=True, typed_token="  GIT   push origin ")
    assert request_type == "approve" and fields["token"] == "  GIT   push origin "  # lo tecleado, no el esperado
    # Rechazar nunca exige ni envia el token.
    assert decision_request(item, approve=False) == (
        "reject",
        {"conversation_id": CONV, "turn_id": "t3", "job_id": "job-1"},
    )


def test_mcp_se_abre_para_obtener_grant_y_token_y_se_decide_con_token_literal() -> None:
    tracker = ApprovalTracker()
    tracker.apply_list([_row(id="mcp:zzz", source="mcp", kind="tool", job_id="", session_id="")])
    item = tracker.get("mcp:mcp:zzz")
    assert item is not None and item.needs_open and not item.decidable
    request_type, fields = open_request(item, active_conversation_id=CONV)
    assert (request_type, fields["operation"], fields["approval_id"]) == ("approval.action", "open", "mcp:zzz")
    opened = tracker.apply_open_result(
        item.key,
        {
            "status": "approval_required",
            "approval_id": "grant-1",
            "confirmation_token": "mcp git_push",
            "expires_at": "2026-11-04T12:05:00Z",
            "details": {"tool": "git_push"},
        },
    )
    assert opened is not None and opened.decidable and opened.grant_id == "grant-1"
    for wrong in ("", "MCP git_push", "mcp git_pus"):
        with pytest.raises(TokenMismatch):
            decision_request(opened, approve=True, typed_token=wrong, active_conversation_id=CONV)
    with pytest.raises(TokenMismatch):  # el bridge tambien exige el token para rechazar
        decision_request(opened, approve=False, active_conversation_id=CONV)
    assert decision_request(opened, approve=False, typed_token=" mcp git_push ", active_conversation_id=CONV) == (
        "approval.action",
        {
            "conversation_id": CONV,
            "operation": "reject",
            "approval_id": "mcp:zzz",
            "grant_id": "grant-1",
            "confirmation_token": "mcp git_push",
        },
    )


def test_open_con_estado_opened_no_cambia_el_pendiente() -> None:
    tracker = ApprovalTracker()
    tracker.apply_list([_row()])
    key = job_key(CONV, "job-1")
    before = tracker.get(key)
    assert tracker.apply_open_result(key, {"status": "opened", "details": {}}) == before


def test_open_resultado_libera_solo_el_envio_de_apertura() -> None:
    tracker = ApprovalTracker()
    tracker.apply_list([_row(id="mcp:zzz", source="mcp", kind="tool", job_id="", session_id="")])
    key = "mcp:mcp:zzz"
    tracker.mark_sending(key)
    opened = tracker.apply_open_result(
        key,
        {"status": "approval_required", "approval_id": "grant", "confirmation_token": "mcp tool"},
    )
    assert opened is not None and opened.status == STATUS_PENDING and opened.decidable


def test_tools_y_kinds_sin_identidad_se_muestran_pero_no_se_deciden() -> None:
    tracker = ApprovalTracker()
    tracker.apply_list(
        [
            _row(id="tools:aaa", source="tools", kind="tool", job_id=""),
            _row(id="raro:bbb", source="raro", kind="otro", job_id=""),
        ]
    )
    assert len(tracker) == 2
    for item in tracker.pending():
        assert not item.decidable and not item.needs_open
        assert item.note
        with pytest.raises(NotActionable):
            decision_request(item, approve=True)
        with pytest.raises(NotActionable):
            open_request(item, active_conversation_id=CONV)
    tools = tracker.get("tools:tools:aaa")
    assert tools is not None and "otra superficie" in tools.note


def test_una_fila_invalida_no_reemplaza_el_inventario() -> None:
    assert from_inbox({"source": "jobs"}) is None
    tracker = ApprovalTracker()
    tracker.apply_list([_row(summary=None, risk=None, created_at=None)])
    before = tracker.pending()
    with pytest.raises(ValueError, match="filas invalidas"):
        tracker.apply_list([{"source": "jobs"}])
    assert tracker.pending() == before
    event = from_event({"type": "approval", "kind": 7, "files": "no-es-lista", "egress": ["x"], "diff": None})
    assert event.files == () and event.egress == "" and event.diff == "" and not event.decidable


def test_egreso_y_diff_se_conservan_para_mostrar() -> None:
    item = from_event(_event(egress={"host": "api.example.com", "bytes": 1200, "vacio": ""}))
    assert item.egress == "bytes=1200, host=api.example.com"
    assert item.diff.startswith("@@")


def test_correlacion_de_requests_y_limpieza_al_retirar() -> None:
    tracker = ApprovalTracker()
    live = tracker.apply_event(_event())
    tracker.register_request("tui-7", live.key, "approve")
    assert tracker.resolve_request("tui-7") == (live.key, "approve")
    assert tracker.resolve_request("tui-7") is None
    tracker.register_request("tui-8", live.key, "open")
    tracker.remove(live.key)
    assert tracker.resolve_request("tui-8") is None and len(tracker) == 0


def test_mark_error_deja_el_pendiente_decidible_con_el_motivo() -> None:
    tracker = ApprovalTracker()
    live = tracker.apply_event(_event())
    tracker.mark_sending(live.key)
    failed = tracker.mark_error(live.key, "La aprobacion ya no esta pendiente")
    assert failed is not None and failed.status == STATUS_PENDING and "ya no esta pendiente" in failed.error
    assert tracker.mark_error("no-existe", "x") is None


def test_list_request_lleva_la_conversacion() -> None:
    assert list_request(CONV) == ("approval.list", {"conversation_id": CONV})
