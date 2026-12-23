"""Pruebas de unidad de la logica de adjuntos del compositor (S8, NEXO-7d6.4).

Sin Textual ni runtime: deteccion de rutas pegadas (incluidos los casos
hostiles), estado del lote en ``AttachmentController`` y registro de la
accion del compositor y del comando de paleta en los puntos de extension S4.
"""

from __future__ import annotations

from pathlib import Path

from nexo.terminal.attachments import (
    MAX_BATCH_ITEMS,
    AttachmentController,
    _item_from_ref,
    detect_pasted_path,
)
from nexo.terminal.palette import palette_commands
from nexo.terminal.screens import attachments as _attachments_screen  # noqa: F401 - el registro ocurre al importar


def _ref(attachment_id: str = "att-1", name: str = "notas.txt") -> dict[str, object]:
    return {
        "attachment_id": attachment_id,
        "display_name": name,
        "mime_type": "text/plain",
        "size_bytes": 12,
        "sha256": "aa",
        "source": "clipboard",
        "extraction_status": "completed",
        "created_at": "2026-11-11T00:00:00",
    }


class TestDetectPastedPath:
    def test_ruta_existente_absoluta_es_detectada(self, tmp_path: Path) -> None:
        target = tmp_path / "notas.txt"
        target.write_text("hola", encoding="utf-8")
        assert detect_pasted_path(str(target)) == str(target)

    def test_texto_normal_no_es_ruta(self, tmp_path: Path) -> None:
        assert detect_pasted_path("hola nexo, arregla el login") is None
        assert detect_pasted_path("") is None
        assert detect_pasted_path("   ") is None

    def test_ruta_inexistente_es_texto_normal(self, tmp_path: Path) -> None:
        assert detect_pasted_path(str(tmp_path / "no-existe.txt")) is None

    def test_multilinea_nunca_es_ruta(self, tmp_path: Path) -> None:
        target = tmp_path / "notas.txt"
        target.write_text("hola", encoding="utf-8")
        assert detect_pasted_path(f"{target}\nsegunda linea") is None

    def test_esquema_uri_rechazado(self) -> None:
        assert detect_pasted_path("file:///etc/passwd") is None
        assert detect_pasted_path("https://example.com/a.txt") is None

    def test_escapes_ansi_literal_no_se_interpretan(self, tmp_path: Path) -> None:
        # Pegado hostil: ESC [ como texto. Existe como archivo solo si el FS lo
        # acepta; la deteccion lo rechaza por caracter de control de todos modos.
        assert detect_pasted_path("\x1b[31m/tmp/rojo\x1b[0m") is None

    def test_nombre_hostil_con_corchetes_es_ruta_si_existe(self, tmp_path: Path) -> None:
        target = tmp_path / "[weird] nombre.txt"
        target.write_text("x", encoding="utf-8")
        assert detect_pasted_path(str(target)) == str(target)

    def test_tope_de_longitud(self) -> None:
        assert detect_pasted_path("a" * 300) is None


class TestAttachmentController:
    def test_lote_aplica_staged_en_orden(self) -> None:
        controller = AttachmentController()
        controller.mark_stage_started()
        assert controller.staging
        controller.apply_staged(
            {
                "type": "attachment.staged",
                "operation_id": "op-1",
                "attachments": [_ref("att-1", "a.txt"), _ref("att-2", "b.txt")],
            }
        )
        assert not controller.staging
        assert controller.operation_id == ""
        assert controller.count() == 2
        assert controller.attachment_ids() == ["att-1", "att-2"]
        assert [item.display_name for item in controller.items()] == ["a.txt", "b.txt"]

    def test_staged_idempotente_no_duplica(self) -> None:
        controller = AttachmentController()
        controller.apply_staged({"type": "attachment.staged", "attachments": [_ref("att-1")]})
        controller.apply_staged({"type": "attachment.staged", "attachments": [_ref("att-1")]})
        assert controller.count() == 1

    def test_progress_memoriza_operation_id_para_cancelar(self) -> None:
        controller = AttachmentController()
        controller.mark_stage_started()
        controller.apply_progress({"type": "attachment.progress", "operation_id": "op-9", "progress": {}})
        assert controller.operation_id == "op-9"

    def test_removed_retira_del_lote(self) -> None:
        controller = AttachmentController()
        controller.apply_staged({"type": "attachment.staged", "attachments": [_ref("att-1"), _ref("att-2")]})
        controller.apply_removed({"type": "attachment.removed", "attachment_id": "att-1"})
        assert controller.attachment_ids() == ["att-2"]

    def test_error_de_stage_detiene_el_estado_de_copia(self) -> None:
        controller = AttachmentController()
        controller.mark_stage_started()
        controller.apply_error("attachment.stage: FileNotFoundError")
        assert not controller.staging
        assert controller.error == "attachment.stage: FileNotFoundError"

    def test_validacion_local_de_ruta(self, tmp_path: Path) -> None:
        controller = AttachmentController()
        assert controller.validate_stage_path("") == "La ruta esta vacia"
        assert controller.validate_stage_path("file:///etc/passwd") == "Ruta no valida"
        assert controller.validate_stage_path("notas.txt") == "La ruta debe ser absoluta"
        assert controller.validate_stage_path(str(tmp_path / "ok.txt")) is None

    def test_limite_del_lote(self) -> None:
        controller = AttachmentController()
        controller.apply_staged(
            {
                "type": "attachment.staged",
                "attachments": [_ref(f"att-{index}") for index in range(MAX_BATCH_ITEMS)],
            }
        )
        assert controller.can_stage() == f"El lote ya tiene {MAX_BATCH_ITEMS} adjuntos"

    def test_clear_descarta_el_lote_al_cambiar_de_conversacion(self) -> None:
        controller = AttachmentController()
        controller.apply_staged({"type": "attachment.staged", "attachments": [_ref()]})
        controller.clear()
        assert controller.count() == 0
        assert controller.attachment_ids() == []

    def test_item_proyecta_solo_campos_publicos(self) -> None:
        item = _item_from_ref({**_ref(), "source_path": "/secreto", "path": "/otro", "texto": "x"})
        assert item.display_name == "notas.txt"
        assert not hasattr(item, "source_path")
        assert "source_path" not in repr(item)


class TestRegistry:
    def test_comando_attach_en_la_paleta(self) -> None:
        titles = [title for title, _help, _action in palette_commands()]
        assert "Adjuntar archivo" in titles
