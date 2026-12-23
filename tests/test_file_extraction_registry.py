from __future__ import annotations

import io
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.context_items import ExtractionStatus
from nexo.event_bus import EventBus
from nexo.extras import ExtraManager
from nexo.extras.availability import OptionalExtraUnavailable
from nexo.file_extraction import FileExtractionLimits, FileExtractionRegistry
from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tools import AgentToolRegistry


def _write_zip(path: Path, members: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)


def test_extracts_text_and_reports_sensitive_category(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    target.write_text("PASSWORD=super-secret-value\n", encoding="utf-8")

    result = FileExtractionRegistry().extract(target, max_chars=1000)

    assert result.extractor == "text"
    assert result.sensitive_category == "environment_secrets"
    assert "super-secret-value" in result.text


def test_legacy_document_conversion_is_gated_and_uses_bounded_arguments(monkeypatch, tmp_path: Path) -> None:
    class FakeManager:
        def verify(self, extra_id: str) -> str:
            assert extra_id == "document-conversion"
            return "verified"

    with pytest.raises(OptionalExtraUnavailable, match="document-conversion"):
        FileExtractionRegistry(extra_manager=ExtraManager(tmp_path)).extract_stream(
            io.BytesIO(b"legacy"),
            display_name="input.doc",
            mime_type="application/msword",
            size_bytes=6,
            max_chars=100,
        )

    document = io.BytesIO()
    with zipfile.ZipFile(document, "w") as archive:
        archive.writestr("word/document.xml", "<document><t>texto convertido</t></document>")
    calls: list[dict[str, object]] = []

    class FakeConverter:
        def convert(self, payload: bytes, **kwargs: object):
            calls.append({"payload": payload, **kwargs})
            from nexo.extras.document_conversion import ConvertedDocument

            return ConvertedDocument(document.getvalue(), ".docx")

    import nexo.extras.document_conversion as conversion

    monkeypatch.setattr(conversion, "create_document_converter", lambda manager: FakeConverter())
    result = FileExtractionRegistry(extra_manager=FakeManager()).extract_stream(
        io.BytesIO(b"legacy"),
        display_name="input.doc",
        mime_type="application/msword",
        size_bytes=6,
        max_chars=100,
    )
    assert "texto convertido" in result.text
    assert calls[0]["source_suffix"] == ".doc"
    assert calls[0]["timeout_seconds"] == 30
    assert calls[0]["max_output_bytes"] == FileExtractionLimits().max_complex_file_bytes


def test_universal_extractor_is_registered_only_after_extra_verification(tmp_path: Path) -> None:
    class FakeManager:
        def __init__(self, installed: bool) -> None:
            self.installed = installed

        def verify(self, extra_id: str) -> str:
            assert extra_id == "universal-extraction"
            if not self.installed:
                raise KeyError(extra_id)
            return "verified"

    database = tmp_path / "sample.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE notes (value TEXT)")
        connection.execute("INSERT INTO notes VALUES ('dato local')")
    payload = database.read_bytes()

    with pytest.raises(OptionalExtraUnavailable, match="universal-extraction"):
        FileExtractionRegistry(extra_manager=FakeManager(False)).extract_stream(
            io.BytesIO(payload),
            display_name=database.name,
            mime_type="application/vnd.sqlite3",
            size_bytes=len(payload),
            max_chars=1000,
        )

    result = FileExtractionRegistry(extra_manager=FakeManager(True)).extract_stream(
        io.BytesIO(payload),
        display_name=database.name,
        mime_type="application/vnd.sqlite3",
        size_bytes=len(payload),
        max_chars=1000,
    )
    assert result.extractor == "sqlite"
    if hasattr(sqlite3.Connection, "deserialize"):
        assert "dato local" in result.text
    else:
        assert result.extraction_status == "metadata_only"
        assert "inspeccion SQLite en memoria" in result.degraded_reason
        assert "dato local" not in result.text


def test_sensitive_read_persists_only_redacted_activity_metadata(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    secret = tmp_path / ".env"
    secret.write_text("PASSWORD=super-secret-value\n", encoding="utf-8")
    context = ProjectContextManager(tmp_path, ".chatbot_data")
    inventory = ProjectInventory(
        project_context=context,
        index_file=context.profile.index_file,
        max_file_chars=1000,
    )
    event_bus = EventBus.for_data_dir(context.profile.data_dir)
    observed = []
    event_bus.subscribe("sensitive_file_read", observed.append)
    evidence = ToolEvidenceLedger.for_data_dir(context.profile.data_dir, event_bus=event_bus)
    registry = AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=RepoPatcher(context),
        shell_runner=SafeShellRunner(project_root=tmp_path, timeout_seconds=10),
        event_bus=event_bus,
        tool_evidence_ledger=evidence,
    )

    result = registry.execute("read_file", path=".env", _source="test")
    persisted = event_bus.replay("sensitive_file_read")[-1]

    assert result.ok
    assert observed[-1].ephemeral_payload["path"] == str(secret.resolve())
    assert result.artifacts["path"] == ".env"
    assert persisted.payload["category"] == "environment_secrets"
    assert persisted.payload["result"] == "ok"
    assert persisted.payload["path_redacted"].endswith("/**/.env")
    assert "super-secret-value" not in str(persisted.to_dict())
    assert "super-secret-value" not in evidence.recent(limit=1)[0].output_excerpt
    assert "super-secret-value" not in evidence.file_path.read_text(encoding="utf-8")
    assert event_bus.store is not None
    assert str(secret.resolve()) not in event_bus.store.file_path.read_text(encoding="utf-8")


def test_extracts_word_excel_and_powerpoint_with_stdlib(tmp_path: Path) -> None:
    docx = tmp_path / "sample.docx"
    xlsx = tmp_path / "sample.xlsx"
    pptx = tmp_path / "sample.pptx"
    _write_zip(
        docx,
        {"word/document.xml": '<w:document xmlns:w="urn:w"><w:body><w:t>Word text</w:t></w:body></w:document>'},
    )
    _write_zip(
        xlsx,
        {
            "xl/worksheets/sheet1.xml": '<worksheet xmlns="urn:x"><sheetData><c><v>Excel text</v></c></sheetData></worksheet>'
        },
    )
    _write_zip(
        pptx,
        {"ppt/slides/slide1.xml": '<p:sld xmlns:p="urn:p" xmlns:a="urn:a"><a:t>Slide text</a:t></p:sld>'},
    )
    registry = FileExtractionRegistry()

    assert "Word text" in registry.extract(docx, max_chars=1000).text
    assert "Excel text" in registry.extract(xlsx, max_chars=1000).text
    assert "Slide text" in registry.extract(pptx, max_chars=1000).text


def test_pdf_and_unknown_formats_degrade_honestly_when_extractor_is_unavailable(tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    unknown = tmp_path / "sample.custom-format"
    pdf.write_bytes(b"%PDF-1.4\n")
    unknown.write_bytes(b"\x00\x01\x02")
    registry = FileExtractionRegistry()

    pdf_result = registry.extract(pdf, max_chars=1000)
    unknown_result = registry.extract(unknown, max_chars=1000)

    assert pdf_result.extractor in {"pdf", "metadata"}
    if pdf_result.extractor == "metadata":
        assert "PDF" in pdf_result.degraded_reason
    assert unknown_result.extractor == "metadata"
    assert unknown_result.degraded is True
    assert "metadatos" in unknown_result.degraded_reason


def test_image_returns_metadata_or_ocr_without_blocking_session(tmp_path: Path) -> None:
    image = tmp_path / "tiny.png"
    image.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
        b"\x00\x00\x00\rIDAT\x08\xd7c\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )

    result = FileExtractionRegistry().extract(image, max_chars=1000)

    assert result.extractor in {"image_metadata", "image_ocr"}
    assert result.text


def test_csv_is_text_and_invalid_budget_is_rejected(tmp_path: Path) -> None:
    csv = tmp_path / "table.csv"
    csv.write_text("name,value\nalpha,1\n", encoding="utf-8")
    registry = FileExtractionRegistry()

    result = registry.extract(csv, max_chars=100)

    assert result.extractor == "text"
    assert result.extraction_status == ExtractionStatus.EXTRACTED.value
    with pytest.raises(ValueError, match="max_chars"):
        registry.extract(csv, max_chars=0)


def test_unknown_format_has_explicit_unsupported_status(tmp_path: Path) -> None:
    unknown = tmp_path / "opaque.bin-format"
    unknown.write_bytes(b"opaque")

    result = FileExtractionRegistry().extract(unknown, max_chars=100)

    assert result.extractor == "metadata"
    assert result.extraction_status == ExtractionStatus.UNSUPPORTED.value
    assert result.degraded_reason


def test_pdf_stream_stops_when_character_budget_is_exhausted(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    class FakePage:
        def __init__(self, index: int) -> None:
            self.index = index

        def extract_text(self) -> str:
            calls.append(self.index)
            return "abcdefghij"

    class FakeReader:
        is_encrypted = False
        pages = [FakePage(index) for index in range(20)]

    real_import = __import__("nexo.file_extraction", fromlist=["importlib"]).importlib.import_module

    def fake_import(name: str):
        if name == "pypdf":
            return SimpleNamespace(PdfReader=lambda _stream: FakeReader())
        return real_import(name)

    monkeypatch.setattr("nexo.file_extraction.importlib.import_module", fake_import)
    result = FileExtractionRegistry().extract_stream(
        io.BytesIO(b"%PDF-fake"),
        display_name="report.pdf",
        mime_type="application/pdf",
        size_bytes=9,
        max_chars=5,
        limits=FileExtractionLimits(max_chars=100, max_pdf_pages=20),
    )

    assert result.extractor == "pdf"
    assert result.extraction_status == ExtractionStatus.TRUNCATED.value
    assert calls == [0]
