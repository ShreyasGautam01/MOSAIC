from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services.chatgpt_archive_import import execute_chatgpt_archive_import
from mosaic.services.chatgpt_attachment_catalog import (
    ChatGPTAttachmentCatalogError,
    catalog_chatgpt_attachments,
)


def _conversation() -> dict:
    return {
        "id": "conversation-1",
        "title": "Attachment catalog test",
        "create_time": 1_700_000_000,
        "update_time": 1_700_000_030,
        "mapping": {
            "node-1": {
                "id": "node-1",
                "parent": None,
                "children": [],
                "message": {
                    "id": "message-1",
                    "author": {"role": "user"},
                    "create_time": 1_700_000_001,
                    "content": {
                        "content_type": "multimodal_text",
                        "parts": [
                            "Please inspect this attachment",
                            {"asset_pointer": "file-a", "content_type": "image"},
                        ],
                    },
                    "metadata": {"attachments": [{"file_id": "file-a"}]},
                },
            }
        },
    }


def _write_archive(path: Path, *, ambiguous_basename: bool = False) -> tuple[bytes, bytes, bytes]:
    first = b"same attachment payload"
    second = first
    third = b"unmapped bytes"
    asset_map = {
        "file-a.dat": "notes.txt",
        "file-b.dat": "notes-copy.txt",
    }
    library = [
        {
            "file_id": "file-a",
            "file_name": "notes.txt",
            "file_extension": "txt",
            "origination_thread_id": "conversation-1",
            "origination_message_id": "message-1",
            "library_artifact_type": "other",
            "content_backing_kind": "sediment",
            "is_visible": True,
        },
        {
            "file_id": "file-b",
            "file_name": "notes-copy.txt",
            "file_extension": "txt",
            "origination_thread_id": "not-in-export",
            "origination_message_id": "not-in-export",
            "library_artifact_type": "other",
            "content_backing_kind": "sediment",
            "is_visible": False,
        },
        {
            "file_id": "file-missing",
            "file_name": "missing.txt",
            "file_extension": "txt",
            "origination_thread_id": "unknown-thread",
            "origination_message_id": "unknown-message",
            "library_artifact_type": "other",
            "content_backing_kind": "sediment",
            "is_visible": True,
        },
    ]
    if ambiguous_basename:
        library = [library[0]]
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("conversations-000.json", json.dumps([_conversation()]))
        archive.writestr("conversation_asset_file_names.json", json.dumps(asset_map))
        archive.writestr("library_files.json", json.dumps(library))
        archive.writestr("file-a.dat", first)
        archive.writestr("file-b.dat", second)
        archive.writestr("orphan.dat", third)
        if ambiguous_basename:
            archive.writestr("nested/file-a.dat", b"different copy")
    return first, second, third


def _setup(tmp_path: Path, *, ambiguous_basename: bool = False):
    data_dir = tmp_path / "mosaic-data"
    settings = Settings(data_dir=data_dir)
    database = Database(data_dir / "mosaic.sqlite3")
    database.migrate()
    workspace_id = ensure_default_workspace(database)
    archive = tmp_path / "chatgpt-export.zip"
    payloads = _write_archive(archive, ambiguous_basename=ambiguous_basename)
    imported = execute_chatgpt_archive_import(
        database,
        settings,
        workspace_id=workspace_id,
        archive_path=archive,
        confirm_local_storage=True,
    )
    return database, settings, workspace_id, archive, imported, payloads


def _catalog(database, settings, workspace_id, imported, **kwargs):
    return catalog_chatgpt_attachments(
        database,
        settings,
        workspace_id=workspace_id,
        source_artifact_id=imported.source_artifact_id,
        confirm_catalog=True,
        **kwargs,
    )


def test_catalogs_assets_and_library_metadata_without_extracting(tmp_path) -> None:
    database, settings, workspace_id, archive, imported, payloads = _setup(tmp_path)

    outcome = _catalog(database, settings, workspace_id, imported)

    assert outcome.asset_count == 3
    assert outcome.mapped_asset_count == 2
    assert outcome.unmapped_asset_count == 1
    assert outcome.total_asset_bytes == sum(map(len, payloads))
    assert outcome.library_record_count == 3
    assert outcome.matched_library_records == 2
    assert outcome.unmatched_library_records == 1
    assert outcome.ambiguous_library_records == 0
    assert outcome.duplicate_content_groups == 1

    with database.connect() as connection:
        assets = connection.execute(
            """SELECT archive_path,original_name,extension,byte_size,sha256
               FROM attachment_assets WHERE source_artifact_id=? ORDER BY archive_path""",
            (imported.source_artifact_id,),
        ).fetchall()
        metadata = connection.execute(
            """SELECT record_index,asset_id,asset_match_status,is_visible
               FROM attachment_metadata WHERE source_artifact_id=? ORDER BY record_index""",
            (imported.source_artifact_id,),
        ).fetchall()
        source = connection.execute(
            "SELECT metadata_json FROM source_artifacts WHERE id=?",
            (imported.source_artifact_id,),
        ).fetchone()

    asset_rows = [dict(row) for row in assets]
    first_asset = next(row for row in asset_rows if row["archive_path"] == "file-a.dat")
    second_asset = next(row for row in asset_rows if row["archive_path"] == "file-b.dat")
    assert first_asset["original_name"] == "notes.txt"
    assert first_asset["extension"] == ".txt"
    assert first_asset["sha256"] == hashlib.sha256(payloads[0]).hexdigest()
    assert first_asset["sha256"] == second_asset["sha256"]
    assert [row["asset_match_status"] for row in metadata] == [
        "matched", "matched", "unmatched"
    ]
    assert [row["is_visible"] for row in metadata] == [1, 0, 1]
    assert metadata[0]["asset_id"] is not None
    assert metadata[1]["asset_id"] is not None
    assert metadata[2]["asset_id"] is None
    assert json.loads(source["metadata_json"])["attachment_catalog"]["asset_count"] == 3

    # The only managed payload remains the original source archive; no extraction occurred.
    with database.connect() as connection:
        source_row = connection.execute(
            "SELECT storage_relpath FROM source_artifacts WHERE id=?",
            (imported.source_artifact_id,),
        ).fetchone()
    managed_archive = settings.data_dir / source_row["storage_relpath"]
    assert managed_archive.is_file()
    assert not (settings.data_dir / "file-a.dat").exists()
    assert archive.is_file()


def test_catalog_is_idempotent_and_does_not_duplicate_rows(tmp_path) -> None:
    database, settings, workspace_id, _, imported, _ = _setup(tmp_path)

    first = _catalog(database, settings, workspace_id, imported)
    second = _catalog(database, settings, workspace_id, imported)

    assert second.asset_count == first.asset_count == 3
    assert second.library_record_count == first.library_record_count == 3
    with database.connect() as connection:
        asset_count = connection.execute(
            "SELECT COUNT(*) FROM attachment_assets WHERE source_artifact_id=?",
            (imported.source_artifact_id,),
        ).fetchone()[0]
        metadata_count = connection.execute(
            "SELECT COUNT(*) FROM attachment_metadata WHERE source_artifact_id=?",
            (imported.source_artifact_id,),
        ).fetchone()[0]
    assert asset_count == 3
    assert metadata_count == 3


def test_duplicate_asset_basename_is_preserved_as_ambiguous(tmp_path) -> None:
    database, settings, workspace_id, _, imported, _ = _setup(
        tmp_path, ambiguous_basename=True
    )

    outcome = _catalog(database, settings, workspace_id, imported)

    assert outcome.asset_count == 4
    assert outcome.ambiguous_library_records == 1
    assert outcome.matched_library_records == 0

    with database.connect() as connection:
        row = connection.execute(
            """SELECT asset_id,asset_match_status FROM attachment_metadata
               WHERE source_artifact_id=? AND record_index=0""",
            (imported.source_artifact_id,),
        ).fetchone()
    assert row["asset_id"] is None
    assert row["asset_match_status"] == "ambiguous"


def test_hash_budget_is_checked_before_writing_catalog_rows(tmp_path) -> None:
    database, settings, workspace_id, _, imported, _ = _setup(tmp_path)

    with pytest.raises(ChatGPTAttachmentCatalogError, match="configured budget"):
        _catalog(database, settings, workspace_id, imported, hash_budget_bytes=1)

    with database.connect() as connection:
        asset_count = connection.execute(
            "SELECT COUNT(*) FROM attachment_assets WHERE source_artifact_id=?",
            (imported.source_artifact_id,),
        ).fetchone()[0]
    assert asset_count == 0


def test_tampered_managed_source_is_rejected_before_cataloguing(tmp_path) -> None:
    database, settings, workspace_id, _, imported, _ = _setup(tmp_path)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT storage_relpath FROM source_artifacts WHERE id=?",
            (imported.source_artifact_id,),
        ).fetchone()
    managed_archive = settings.data_dir / row["storage_relpath"]
    original_bytes = managed_archive.read_bytes()
    managed_archive.write_bytes(original_bytes + b"tampered")

    try:
        with pytest.raises(ChatGPTAttachmentCatalogError, match="SHA-256 integrity"):
            _catalog(database, settings, workspace_id, imported)
        with database.connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM attachment_assets WHERE source_artifact_id=?",
                (imported.source_artifact_id,),
            ).fetchone()[0]
        assert count == 0
    finally:
        managed_archive.write_bytes(original_bytes)


def test_catalog_requires_explicit_confirmation(tmp_path) -> None:
    database, settings, workspace_id, _, imported, _ = _setup(tmp_path)

    with pytest.raises(ChatGPTAttachmentCatalogError, match="Explicit confirmation"):
        catalog_chatgpt_attachments(
            database,
            settings,
            workspace_id=workspace_id,
            source_artifact_id=imported.source_artifact_id,
            confirm_catalog=False,
        )
