from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services.chatgpt_archive_import import execute_chatgpt_archive_import
from mosaic.services.chatgpt_attachment_catalog import catalog_chatgpt_attachments
from mosaic.services.chatgpt_attachment_relationships import (
    ChatGPTAttachmentRelationshipError,
    resolve_chatgpt_attachment_relationships,
)


def _mapping_conversation(
    conversation_id: str = "conversation-1",
    *,
    duplicate_message_ids: bool = False,
) -> dict:
    first_id = "repeated" if duplicate_message_ids else "message-1"
    second_id = "repeated" if duplicate_message_ids else "message-2"
    return {
        "id": conversation_id,
        "title": "Attachment relationship fixture",
        "create_time": 1_700_000_000,
        "update_time": 1_700_000_030,
        "mapping": {
            "node-a": {
                "id": "node-a",
                "parent": None,
                "children": ["node-b"],
                "message": {
                    "id": first_id,
                    "author": {"role": "user"},
                    "create_time": 1_700_000_001,
                    "content": {
                        "content_type": "multimodal_text",
                        "parts": [
                            "Review this",
                            {"asset_pointer": "file-a", "content_type": "image"},
                        ],
                    },
                    "metadata": {"attachments": [{"file_id": "file-a"}]},
                },
            },
            "node-b": {
                "id": "node-b",
                "parent": "node-a",
                "children": [],
                "message": {
                    "id": second_id,
                    "author": {"role": "assistant"},
                    "create_time": 1_700_000_002,
                    "content": {
                        "content_type": "text",
                        "parts": ["The follow-up message"],
                    },
                    "metadata": {},
                },
            },
        },
    }


def _flat_conversation() -> dict:
    return {
        "id": "conversation-flat",
        "title": "Flat duplicate ID fixture",
        "messages": [
            {
                "id": "repeated",
                "role": "user",
                "content": {
                    "content_type": "multimodal_text",
                    "parts": [{"asset_pointer": "file-a"}],
                },
            },
            {
                "id": "repeated",
                "role": "assistant",
                "content": {
                    "content_type": "multimodal_text",
                    "parts": [{"asset_pointer": "file-a"}],
                },
            },
        ],
    }


def _library_record(
    *,
    file_id: str = "file-a",
    file_name: str = "notes.txt",
    thread_id: str | None = "conversation-1",
    message_id: str | None = "message-1",
) -> dict:
    return {
        "file_id": file_id,
        "file_name": file_name,
        "file_extension": "txt",
        "origination_thread_id": thread_id,
        "origination_message_id": message_id,
        "library_artifact_type": "other",
        "content_backing_kind": "sediment",
        "is_visible": True,
    }


def _write_archive(
    path: Path,
    conversations: list[dict],
    library_records: list[dict],
    *,
    duplicate_asset_basename: bool = False,
    include_assets: bool = True,
) -> None:
    asset_map = {
        "file-a.dat": "notes.txt",
        "file-b.dat": "second.txt",
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("conversations-000.json", json.dumps(conversations))
        archive.writestr("conversation_asset_file_names.json", json.dumps(asset_map))
        archive.writestr("library_files.json", json.dumps(library_records))
        if include_assets:
            archive.writestr("file-a.dat", b"first attachment payload")
            archive.writestr("file-b.dat", b"second attachment payload")
            if duplicate_asset_basename:
                archive.writestr("nested/file-a.dat", b"second file with same basename")


def _setup(
    tmp_path: Path,
    conversations: list[dict],
    library_records: list[dict],
    *,
    duplicate_asset_basename: bool = False,
    include_assets: bool = True,
):
    data_dir = tmp_path / "mosaic-data"
    settings = Settings(data_dir=data_dir)
    database = Database(data_dir / "mosaic.sqlite3")
    database.migrate()
    workspace_id = ensure_default_workspace(database)
    archive = tmp_path / "chatgpt-export.zip"
    _write_archive(
        archive,
        conversations,
        library_records,
        duplicate_asset_basename=duplicate_asset_basename,
        include_assets=include_assets,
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
    return database, settings, workspace_id, imported, catalogued


def _resolve(database, settings, workspace_id, imported):
    return resolve_chatgpt_attachment_relationships(
        database,
        settings,
        workspace_id=workspace_id,
        source_artifact_id=imported.source_artifact_id,
        confirm_linking=True,
    )


def test_resolves_message_pointers_and_library_origination_ids(tmp_path) -> None:
    library = [
        _library_record(),
        _library_record(
            file_id="file-b",
            file_name="second.txt",
            thread_id="missing-conversation",
            message_id="missing-message",
        ),
        _library_record(
            file_id="file-missing",
            file_name="missing.txt",
            thread_id="missing-conversation-2",
            message_id="missing-message-2",
        ),
    ]
    database, settings, workspace_id, imported, catalogued = _setup(
        tmp_path, [_mapping_conversation()], library
    )

    outcome = _resolve(database, settings, workspace_id, imported)

    assert catalogued.asset_count == 2
    assert outcome.message_pointer_references == 2
    assert outcome.library_origin_references == 3
    assert outcome.assets_resolved == 4
    assert outcome.assets_not_found == 1
    assert outcome.assets_ambiguous == 0
    assert outcome.messages_resolved == 3
    assert outcome.conversations_not_found == 2

    with database.connect() as connection:
        pointer_rows = connection.execute(
            """SELECT message_id,asset_id,asset_resolution_status,message_resolution_status
               FROM attachment_references
               WHERE source_artifact_id=? AND reference_type='message_pointer'
               ORDER BY raw_reference,reference_key""",
            (imported.source_artifact_id,),
        ).fetchall()
        origin_rows = connection.execute(
            """SELECT asset_id,message_id,asset_resolution_status,message_resolution_status
               FROM attachment_references
               WHERE source_artifact_id=? AND reference_type='library_origin'
               ORDER BY raw_reference,reference_key""",
            (imported.source_artifact_id,),
        ).fetchall()
        source = connection.execute(
            "SELECT metadata_json FROM source_artifacts WHERE id=?",
            (imported.source_artifact_id,),
        ).fetchone()

    assert len(pointer_rows) == 2
    assert all(row["message_id"] is not None for row in pointer_rows)
    assert all(row["asset_id"] is not None for row in pointer_rows)
    assert all(row["message_resolution_status"] == "resolved" for row in pointer_rows)
    assert origin_rows[0]["message_id"] is not None
    assert origin_rows[0]["asset_resolution_status"] == "resolved"
    assert origin_rows[1]["message_resolution_status"] == "conversation_not_found"
    assert origin_rows[2]["asset_resolution_status"] == "asset_not_found"
    relationship_summary = json.loads(source["metadata_json"])["attachment_relationships"]
    assert relationship_summary["total"] == 5


def test_duplicate_provider_message_ids_are_ambiguous_for_library_origin(tmp_path) -> None:
    library = [
        _library_record(message_id="repeated"),
    ]
    database, settings, workspace_id, imported, _ = _setup(
        tmp_path,
        [_mapping_conversation(duplicate_message_ids=True)],
        library,
    )

    outcome = _resolve(database, settings, workspace_id, imported)

    # The first message has both a content pointer and a metadata attachment pointer.
    assert outcome.message_pointer_references == 2
    assert outcome.library_origin_references == 1
    assert outcome.messages_resolved == 2
    assert outcome.messages_ambiguous == 1

    with database.connect() as connection:
        pointers = connection.execute(
            """SELECT message_id,message_resolution_status
               FROM attachment_references
               WHERE source_artifact_id=? AND reference_type='message_pointer'""",
            (imported.source_artifact_id,),
        ).fetchall()
        origin = connection.execute(
            """SELECT message_id,message_resolution_status
               FROM attachment_references
               WHERE source_artifact_id=? AND reference_type='library_origin'""",
            (imported.source_artifact_id,),
        ).fetchone()

    assert len(pointers) == 2
    assert all(row["message_id"] is not None for row in pointers)
    assert all(row["message_resolution_status"] == "resolved" for row in pointers)
    assert origin["message_id"] is None
    assert origin["message_resolution_status"] == "message_ambiguous"


def test_flat_duplicate_ids_resolve_pointers_but_keep_raw_origin_ambiguous(tmp_path) -> None:
    library = [_library_record(thread_id="conversation-flat", message_id="repeated")]
    database, settings, workspace_id, imported, _ = _setup(
        tmp_path, [_flat_conversation()], library
    )

    outcome = _resolve(database, settings, workspace_id, imported)

    assert outcome.message_pointer_references == 2
    assert outcome.messages_resolved == 2
    assert outcome.messages_ambiguous == 1

    with database.connect() as connection:
        pointers = connection.execute(
            """SELECT message_id,message_resolution_status
               FROM attachment_references
               WHERE source_artifact_id=? AND reference_type='message_pointer'""",
            (imported.source_artifact_id,),
        ).fetchall()
        origin = connection.execute(
            """SELECT message_id,message_resolution_status
               FROM attachment_references
               WHERE source_artifact_id=? AND reference_type='library_origin'""",
            (imported.source_artifact_id,),
        ).fetchone()

    assert len({row["message_id"] for row in pointers}) == 2
    assert all(row["message_resolution_status"] == "resolved" for row in pointers)
    assert origin["message_id"] is None
    assert origin["message_resolution_status"] == "message_ambiguous"


def test_duplicate_asset_basenames_are_not_guessed(tmp_path) -> None:
    database, settings, workspace_id, imported, catalogued = _setup(
        tmp_path,
        [_mapping_conversation()],
        [_library_record()],
        duplicate_asset_basename=True,
    )

    outcome = _resolve(database, settings, workspace_id, imported)

    assert catalogued.asset_count == 3
    assert outcome.assets_ambiguous == 3
    with database.connect() as connection:
        rows = connection.execute(
            """SELECT asset_id,asset_resolution_status
               FROM attachment_references WHERE source_artifact_id=?""",
            (imported.source_artifact_id,),
        ).fetchall()
    assert len(rows) == 3
    assert all(row["asset_id"] is None for row in rows)
    assert all(row["asset_resolution_status"] == "asset_ambiguous" for row in rows)


def test_zero_attachment_catalog_is_a_valid_noop(tmp_path) -> None:
    library = []
    database, settings, workspace_id, imported, catalogued = _setup(
        tmp_path,
        [_mapping_conversation()],
        library,
        include_assets=False,
    )

    outcome = _resolve(database, settings, workspace_id, imported)

    assert catalogued.asset_count == 0
    # Source pointers are still retained even when no physical assets are present.
    assert outcome.total_references == 2
    assert outcome.message_pointer_references == 2
    assert outcome.assets_not_found == 2
    assert outcome.messages_resolved == 2


def test_relationship_resolution_requires_explicit_confirmation(tmp_path) -> None:
    database, settings, workspace_id, imported, _ = _setup(
        tmp_path, [_mapping_conversation()], []
    )

    with pytest.raises(ChatGPTAttachmentRelationshipError, match="Explicit confirmation"):
        resolve_chatgpt_attachment_relationships(
            database,
            settings,
            workspace_id=workspace_id,
            source_artifact_id=imported.source_artifact_id,
            confirm_linking=False,
        )


def test_relationship_resolution_is_idempotent(tmp_path) -> None:
    database, settings, workspace_id, imported, _ = _setup(
        tmp_path, [_mapping_conversation()], [_library_record()]
    )

    first = _resolve(database, settings, workspace_id, imported)
    second = _resolve(database, settings, workspace_id, imported)

    assert second.total_references == first.total_references
    assert second.message_pointer_references == first.message_pointer_references
    with database.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM attachment_references WHERE source_artifact_id=?",
            (imported.source_artifact_id,),
        ).fetchone()[0]
    assert count == first.total_references
