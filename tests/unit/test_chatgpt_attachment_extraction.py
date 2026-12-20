from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services.chatgpt_archive_import import execute_chatgpt_archive_import
from mosaic.services.chatgpt_attachment_catalog import catalog_chatgpt_attachments
from mosaic.services.chatgpt_attachment_extraction import (
    ChatGPTAttachmentExtractionError,
    extract_chatgpt_attachment_text,
)


def _minimal_conversation() -> dict:
    return {
        "id": "conversation-extraction-fixture",
        "title": "Attachment text extraction",
        "create_time": 1_700_000_000,
        "update_time": 1_700_000_030,
        "mapping": {
            "root": {
                "id": "root",
                "parent": None,
                "children": [],
                "message": None,
            }
        },
    }


def _make_docx() -> bytes:
    document_xml = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:r><w:t>Extracted DOCX fixture</w:t></w:r></w:p>
    <w:p><w:r><w:t>Second paragraph</w:t></w:r></w:p>
  </w:body>
</w:document>"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as document:
        document.writestr("[Content_Types].xml", b"<Types/>")
        document.writestr("word/document.xml", document_xml)
    return buffer.getvalue()


def _make_pdf() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject()
    font.update({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_reference = writer._add_object(font)
    resources = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_reference})
    })
    page[NameObject("/Resources")] = resources
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 72 720 Td (MOSAIC PDF fixture) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _make_archive(
    path: Path,
    *,
    ambiguous_type: bool = False,
    malicious_docx: bool = False,
) -> dict[str, bytes]:
    text_payload = b"Plain text attachment\nSecond line."
    docx_payload = _make_docx()
    if malicious_docx:
        xml = """<!DOCTYPE w:document [<!ENTITY x "expanded">]>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:body><w:p><w:r><w:t>&x;</w:t></w:r></w:p></w:body></w:document>""".encode("utf-16")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as document:
            document.writestr("[Content_Types].xml", b"<Types/>")
            document.writestr("word/document.xml", xml)
        docx_payload = buffer.getvalue()

    nested_buffer = io.BytesIO()
    with zipfile.ZipFile(nested_buffer, "w") as nested:
        nested.writestr("nested.txt", "This nested archive must not be extracted.")

    large_payload = b"x" * 2048
    pdf_payload = _make_pdf()
    assets = {
        "file-a.dat": text_payload,
        "file-b.dat": text_payload,
        "file-c.dat": docx_payload,
        "file-d.dat": nested_buffer.getvalue(),
        "file-e.dat": large_payload,
        "file-f.dat": pdf_payload,
    }
    asset_map = {
        "file-a.dat": "notes.txt",
        "file-b.dat": "notes-copy.txt",
        "file-c.dat": "report.docx",
        "file-d.dat": "bundle.zip",
        "file-e.dat": "large.txt",
        "file-f.dat": "report.pdf",
    }
    library_records = []
    if ambiguous_type:
        library_records.append({
            "file_id": "file-a",
            "file_name": "notes.txt",
            "file_extension": "pdf",
            "origination_thread_id": "conversation-extraction-fixture",
            "origination_message_id": "not-present",
            "library_artifact_type": "other",
            "content_backing_kind": "sediment",
            "is_visible": True,
        })

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("conversations-000.json", json.dumps([_minimal_conversation()]))
        archive.writestr("conversation_asset_file_names.json", json.dumps(asset_map))
        archive.writestr("library_files.json", json.dumps(library_records))
        for name, payload in assets.items():
            archive.writestr(name, payload)
    return assets


def _setup(
    tmp_path: Path,
    *,
    ambiguous_type: bool = False,
    malicious_docx: bool = False,
):
    data_dir = tmp_path / "mosaic-data"
    settings = Settings(data_dir=data_dir)
    database = Database(data_dir / "mosaic.sqlite3")
    database.migrate()
    workspace_id = ensure_default_workspace(database)
    archive = tmp_path / "chatgpt-export.zip"
    assets = _make_archive(
        archive,
        ambiguous_type=ambiguous_type,
        malicious_docx=malicious_docx,
    )
    imported = execute_chatgpt_archive_import(
        database,
        settings,
        workspace_id=workspace_id,
        archive_path=archive,
        confirm_local_storage=True,
    )
    catalogued = catalog_chatgpt_attachments(
        database,
        settings,
        workspace_id=workspace_id,
        source_artifact_id=imported.source_artifact_id,
        confirm_catalog=True,
    )
    return database, settings, workspace_id, imported, catalogued, assets


def _extract(database, settings, workspace_id, imported, **kwargs):
    return extract_chatgpt_attachment_text(
        database,
        settings,
        workspace_id=workspace_id,
        source_artifact_id=imported.source_artifact_id,
        confirm_extraction=True,
        **kwargs,
    )


def test_extracts_txt_docx_pdf_and_deduplicates_identical_content(tmp_path) -> None:
    database, settings, workspace_id, imported, catalogued, assets = _setup(tmp_path)

    outcome = _extract(
        database,
        settings,
        workspace_id,
        imported,
        max_asset_bytes=1024,
        max_total_bytes=2 * 1024 * 1024,
    )

    assert catalogued.asset_count == 6
    assert outcome.asset_count == 6
    assert outcome.newly_processed == 6
    assert outcome.already_processed == 0
    assert outcome.reused_content_extractions == 1
    assert outcome.extracted == 4
    assert outcome.unsupported_type == 1
    assert outcome.too_large == 1
    assert outcome.distinct_extractions == 5
    assert outcome.bytes_read == (
        len(assets["file-a.dat"]) + len(assets["file-c.dat"]) + len(assets["file-f.dat"])
    )

    with database.connect() as connection:
        rows = connection.execute(
            """SELECT asset.archive_path,link.extraction_id,ex.extraction_status,
                      ex.effective_extension,ex.extracted_text
               FROM attachment_asset_extractions link
               JOIN attachment_assets asset ON asset.id=link.asset_id
               JOIN attachment_extractions ex ON ex.id=link.extraction_id
               WHERE link.source_artifact_id=?
               ORDER BY asset.archive_path""",
            (imported.source_artifact_id,),
        ).fetchall()
        stored_text = connection.execute(
            """SELECT effective_extension,extracted_text
               FROM attachment_extractions
               WHERE workspace_id=(SELECT workspace_id FROM source_artifacts WHERE id=?)
                 AND extraction_status='extracted'""",
            (imported.source_artifact_id,),
        ).fetchall()

    by_path = {row["archive_path"]: row for row in rows}
    assert by_path["file-a.dat"]["extracted_text"] == "Plain text attachment\nSecond line."
    assert by_path["file-b.dat"]["extraction_id"] == by_path["file-a.dat"]["extraction_id"]
    assert "Extracted DOCX fixture" in by_path["file-c.dat"]["extracted_text"]
    assert "Second paragraph" in by_path["file-c.dat"]["extracted_text"]
    assert "MOSAIC PDF fixture" in by_path["file-f.dat"]["extracted_text"]
    assert by_path["file-d.dat"]["extraction_status"] == "unsupported_type"
    assert by_path["file-e.dat"]["extraction_status"] == "too_large"
    assert {row["effective_extension"] for row in stored_text} == {".txt", ".docx", ".pdf"}

    # Payload binaries remain in the original ZIP; extracted text is stored separately.
    source = database.connect()
    try:
        row = source.execute(
            "SELECT storage_relpath FROM source_artifacts WHERE id=?",
            (imported.source_artifact_id,),
        ).fetchone()
    finally:
        source.close()
    assert (settings.data_dir / row["storage_relpath"]).is_file()
    assert not (settings.data_dir / "file-a.dat").exists()


def test_extraction_is_idempotent_and_resumes_without_reading_payloads(tmp_path) -> None:
    database, settings, workspace_id, imported, _, _ = _setup(tmp_path)

    first = _extract(database, settings, workspace_id, imported)
    second = _extract(database, settings, workspace_id, imported)

    assert second.newly_processed == 0
    assert second.already_processed == first.asset_count == 6
    assert second.bytes_read == 0
    assert second.distinct_extractions == first.distinct_extractions

    with database.connect() as connection:
        asset_links = connection.execute(
            "SELECT COUNT(*) FROM attachment_asset_extractions WHERE source_artifact_id=?",
            (imported.source_artifact_id,),
        ).fetchone()[0]
    assert asset_links == 6


def test_conflicting_file_extensions_are_not_guessed(tmp_path) -> None:
    database, settings, workspace_id, imported, _, _ = _setup(
        tmp_path, ambiguous_type=True
    )

    outcome = _extract(database, settings, workspace_id, imported)

    assert outcome.ambiguous_type == 1
    with database.connect() as connection:
        row = connection.execute(
            """SELECT ex.extraction_status,ex.effective_extension
               FROM attachment_asset_extractions link
               JOIN attachment_assets asset ON asset.id=link.asset_id
               JOIN attachment_extractions ex ON ex.id=link.extraction_id
               WHERE link.source_artifact_id=? AND asset.archive_path='file-a.dat'""",
            (imported.source_artifact_id,),
        ).fetchone()
    assert row["extraction_status"] == "ambiguous_type"
    assert row["effective_extension"] == "[ambiguous]"


def test_docx_with_dtd_is_rejected_without_expanding_entities(tmp_path) -> None:
    database, settings, workspace_id, imported, _, _ = _setup(
        tmp_path, malicious_docx=True
    )

    outcome = _extract(database, settings, workspace_id, imported)

    assert outcome.corrupt == 1
    with database.connect() as connection:
        row = connection.execute(
            """SELECT ex.extraction_status,ex.error_code
               FROM attachment_asset_extractions link
               JOIN attachment_assets asset ON asset.id=link.asset_id
               JOIN attachment_extractions ex ON ex.id=link.extraction_id
               WHERE link.source_artifact_id=? AND asset.archive_path='file-c.dat'""",
            (imported.source_artifact_id,),
        ).fetchone()
    assert row["extraction_status"] == "corrupt"
    assert row["error_code"] == "docx_dtd_not_allowed"


def test_archive_integrity_is_verified_before_extraction(tmp_path) -> None:
    database, settings, workspace_id, imported, _, _ = _setup(tmp_path)

    with database.connect() as connection:
        source = connection.execute(
            "SELECT storage_relpath FROM source_artifacts WHERE id=?",
            (imported.source_artifact_id,),
        ).fetchone()
    managed_archive = settings.data_dir / source["storage_relpath"]
    original = managed_archive.read_bytes()
    managed_archive.write_bytes(original + b"tampered")

    try:
        with pytest.raises(ChatGPTAttachmentExtractionError, match="SHA-256 integrity"):
            _extract(database, settings, workspace_id, imported)
        with database.connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM attachment_asset_extractions WHERE source_artifact_id=?",
                (imported.source_artifact_id,),
            ).fetchone()[0]
        assert count == 0
    finally:
        managed_archive.write_bytes(original)


def test_extraction_requires_explicit_confirmation_and_storage_permission(tmp_path) -> None:
    database, settings, workspace_id, imported, _, _ = _setup(tmp_path)

    with pytest.raises(ChatGPTAttachmentExtractionError, match="Explicit confirmation"):
        extract_chatgpt_attachment_text(
            database,
            settings,
            workspace_id=workspace_id,
            source_artifact_id=imported.source_artifact_id,
            confirm_extraction=False,
        )

    with database.transaction() as connection:
        connection.execute(
            """UPDATE provider_policies SET allow_store=0
               WHERE workspace_id=? AND provider='chatgpt' AND product='consumer_chat'""",
            (workspace_id,),
        )

    with pytest.raises(ChatGPTAttachmentExtractionError, match="not currently permitted"):
        _extract(database, settings, workspace_id, imported)


def test_extracting_text_respects_character_cap(tmp_path) -> None:
    database, settings, workspace_id, imported, _, _ = _setup(tmp_path)

    outcome = _extract(
        database,
        settings,
        workspace_id,
        imported,
        max_text_chars=5,
    )

    assert outcome.truncated >= 1
    with database.connect() as connection:
        row = connection.execute(
            """SELECT ex.extraction_status,ex.extracted_text,ex.is_truncated
               FROM attachment_asset_extractions link
               JOIN attachment_assets asset ON asset.id=link.asset_id
               JOIN attachment_extractions ex ON ex.id=link.extraction_id
               WHERE link.source_artifact_id=? AND asset.archive_path='file-a.dat'""",
            (imported.source_artifact_id,),
        ).fetchone()
    assert row["extraction_status"] == "truncated"
    assert row["extracted_text"] == "Plain"
    assert row["is_truncated"] == 1
