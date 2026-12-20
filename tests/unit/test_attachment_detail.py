from __future__ import annotations

import hashlib
import json
import uuid

from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace, get_attachment_detail


def _id() -> str:
    return str(uuid.uuid4())


def test_attachment_detail_returns_extraction_library_metadata_and_relationship_evidence(
    database: Database,
) -> None:
    workspace_id = ensure_default_workspace(database)
    now = "2026-12-21T00:00:00+00:00"
    source_id, asset_id, metadata_id = _id(), _id(), _id()
    extraction_id, reference_id = _id(), _id()
    source_hash = hashlib.sha256(b"managed source archive").hexdigest()
    asset_hash = hashlib.sha256(b"attachment source bytes").hexdigest()
    extracted_text = "A source-grounded attachment excerpt with important context."

    with database.transaction() as connection:
        connection.execute(
            """INSERT INTO source_artifacts(
                id,workspace_id,provider,source_type,original_filename,storage_relpath,
                sha256,byte_size,mime_type,imported_at,parser_name,parser_version,
                parse_status,policy_status,retention_state,metadata_json
            ) VALUES (?,?, 'chatgpt','archive','chatgpt-export.zip','sources/example.zip',
                      ?,100,'application/zip',?,'chatgpt_export_batches','0.3.0',
                      'complete','unreviewed','retain','{}')""",
            (source_id, workspace_id, source_hash, now),
        )
        connection.execute(
            """INSERT INTO attachment_assets(
                id,workspace_id,source_artifact_id,archive_path,asset_key,original_name,
                extension,byte_size,sha256,zip_crc32,catalog_version,catalogued_at
            ) VALUES (?,?,?,'file-a.dat','file-a.dat','reference-notes.txt','.txt',
                      27,?,123,'0.1.0',?)""",
            (asset_id, workspace_id, source_id, asset_hash, now),
        )
        connection.execute(
            """INSERT INTO attachment_metadata(
                id,workspace_id,source_artifact_id,record_index,asset_id,
                provider_file_id,file_name,file_extension,origination_thread_id,
                origination_message_id,library_artifact_type,content_backing_kind,
                is_visible,asset_match_status,metadata_json,catalogued_at
            ) VALUES (?,?,?,0,?,'file-a','reference-notes.txt','txt',
                      'conversation-original','message-original','document','sediment',
                      1,'matched',?,?)""",
            (metadata_id, workspace_id, source_id, asset_id, '{"mime_type":"text/plain"}', now),
        )
        connection.execute(
            """INSERT INTO attachment_extractions(
                id,workspace_id,sha256,effective_extension,extractor_name,extractor_version,
                extraction_status,extracted_text,text_sha256,character_count,is_truncated,
                error_code,metadata_json,extracted_at
            ) VALUES (?,?,?,'.txt','mosaic_attachment_text','0.1.0',
                      'extracted',?,?,?,0,NULL,'{"encoding":"utf-8"}',?)""",
            (
                extraction_id,
                workspace_id,
                asset_hash,
                extracted_text,
                hashlib.sha256(extracted_text.encode("utf-8")).hexdigest(),
                len(extracted_text),
                now,
            ),
        )
        connection.execute(
            """INSERT INTO attachment_asset_extractions(
                id,workspace_id,source_artifact_id,asset_id,extraction_id,
                extractor_version,effective_extension,linked_at
            ) VALUES (?,?,?,?,?,'0.1.0','.txt',?)""",
            (_id(), workspace_id, source_id, asset_id, extraction_id, now),
        )
        connection.execute(
            """INSERT INTO attachment_references(
                id,workspace_id,source_artifact_id,reference_key,reference_type,
                asset_id,metadata_id,conversation_id,message_id,
                provider_conversation_id,provider_message_id,archive_entry_path,
                raw_reference,normalized_asset_key,asset_resolution_status,
                message_resolution_status,resolver_version,evidence_json,created_at
            ) VALUES (?,?,?,?,'library_origin',?,?,NULL,NULL,
                      'conversation-original','message-original',NULL,
                      'file-a','file-a.dat','resolved','conversation_only',
                      '0.1.0','{"source":"library_files.json"}',?)""",
            (
                reference_id,
                workspace_id,
                source_id,
                "a" * 64,
                asset_id,
                metadata_id,
                now,
            ),
        )

    result = get_attachment_detail(database, workspace_id, asset_id)

    assert result is not None
    assert result["asset"]["original_name"] == "reference-notes.txt"
    assert result["asset"]["source_filename"] == "chatgpt-export.zip"
    assert len(result["asset"]["sha256"]) == 64
    assert result["is_indexed"] is False
    assert len(result["library_records"]) == 1
    assert result["library_records"][0]["provider_file_id"] == "file-a"
    assert result["library_records"][0]["metadata"] == {"mime_type": "text/plain"}
    assert len(result["references"]) == 1
    assert result["references"][0]["reference_type"] == "library_origin"
    assert result["references"][0]["message_resolution_status"] == "conversation_only"
    assert result["references"][0]["evidence"] == {"source": "library_files.json"}
    assert result["extraction"]["extraction_status"] == "extracted"
    assert result["extraction"]["extracted_text"] == extracted_text
    assert result["extraction"]["metadata"] == {"encoding": "utf-8"}


def test_attachment_detail_is_workspace_scoped_and_hides_deleted_sources(
    database: Database,
) -> None:
    workspace_id = ensure_default_workspace(database)
    now = "2026-12-21T00:00:00+00:00"
    source_id, asset_id = _id(), _id()
    with database.transaction() as connection:
        connection.execute(
            """INSERT INTO source_artifacts(
                id,workspace_id,provider,source_type,original_filename,storage_relpath,
                sha256,byte_size,mime_type,imported_at,parser_name,parser_version,
                parse_status,policy_status,retention_state,metadata_json
            ) VALUES (?,?, 'chatgpt','archive','deleted.zip','sources/deleted.zip',
                      ?,1,'application/zip',?,'chatgpt_export_batches','0.3.0',
                      'complete','unreviewed','deleted','{}')""",
            (
                source_id,
                workspace_id,
                hashlib.sha256(b"deleted source").hexdigest(),
                now,
            ),
        )
        connection.execute(
            """INSERT INTO attachment_assets(
                id,workspace_id,source_artifact_id,archive_path,asset_key,original_name,
                extension,byte_size,sha256,zip_crc32,catalog_version,catalogued_at
            ) VALUES (?,?,?,'file-a.dat','file-a.dat','deleted.txt','.txt',
                      1,?,1,'0.1.0',?)""",
            (
                asset_id,
                workspace_id,
                source_id,
                hashlib.sha256(b"x").hexdigest(),
                now,
            ),
        )

    assert get_attachment_detail(database, workspace_id, asset_id) is None
    assert get_attachment_detail(database, "another-workspace", asset_id) is None
