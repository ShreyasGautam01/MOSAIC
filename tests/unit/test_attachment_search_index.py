from __future__ import annotations

import hashlib
import uuid

from mosaic.db.database import Database
from mosaic.repositories import (
    ensure_default_workspace,
    record_user_permissions,
    search_attachments,
)


def _id() -> str:
    return str(uuid.uuid4())


def _seed_extracted_asset(database: Database, workspace_id: str) -> tuple[str, str]:
    now = "2026-12-21T00:00:00+00:00"
    source_id = _id()
    asset_id = _id()
    extraction_id = _id()
    source_hash = hashlib.sha256(b"source archive").hexdigest()
    asset_hash = hashlib.sha256(b"attachment bytes").hexdigest()
    text = "Quantum reference material explains eigenvalues and linear operators."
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
            ) VALUES (?,?,?,'file-a.dat','file-a.dat','quantum-notes.txt','.txt',
                      16,?,123,'0.1.0',?)""",
            (asset_id, workspace_id, source_id, asset_hash, now),
        )
        connection.execute(
            """INSERT INTO attachment_extractions(
                id,workspace_id,sha256,effective_extension,extractor_name,extractor_version,
                extraction_status,extracted_text,text_sha256,character_count,is_truncated,
                error_code,metadata_json,extracted_at
            ) VALUES (?,?,?,'.txt','mosaic_attachment_text','0.1.0',
                      'extracted',?,?,?,0,NULL,'{}',?)""",
            (
                extraction_id,
                workspace_id,
                asset_hash,
                text,
                hashlib.sha256(text.encode("utf-8")).hexdigest(),
                len(text),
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
    return source_id, asset_id


def _set_attachment_index_permission(database: Database, workspace_id: str, enabled: bool) -> None:
    record_user_permissions(
        database,
        workspace_id,
        "chatgpt",
        allow_store=True,
        allow_index=False,
        allow_attachment_index=enabled,
        allow_derive=False,
        allow_strategy_analysis=False,
        allow_cross_provider_transfer=False,
    )


def test_attachment_search_is_absent_until_attachment_permission_is_enabled(database: Database) -> None:
    workspace_id = ensure_default_workspace(database)
    _set_attachment_index_permission(database, workspace_id, False)
    source_id, _ = _seed_extracted_asset(database, workspace_id)

    assert search_attachments(database, workspace_id, "quantum eigenvalues") == []
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM attachments_fts").fetchone()[0] == 0

    _set_attachment_index_permission(database, workspace_id, True)

    results = search_attachments(database, workspace_id, "quantum eigenvalues")
    assert len(results) == 1
    assert results[0]["source_artifact_id"] == source_id
    assert results[0]["file_name"] == "quantum-notes.txt"
    assert results[0]["file_extension"] == ".txt"
    assert "Quantum reference material" in results[0]["excerpt"]

    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM attachments_fts").fetchone()[0] == 1

    _set_attachment_index_permission(database, workspace_id, False)

    assert search_attachments(database, workspace_id, "quantum eigenvalues") == []
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM attachments_fts").fetchone()[0] == 0


def test_enabling_attachment_permission_rebuilds_existing_search_rows(database: Database) -> None:
    workspace_id = ensure_default_workspace(database)
    _set_attachment_index_permission(database, workspace_id, True)
    source_id, _ = _seed_extracted_asset(database, workspace_id)

    results = search_attachments(database, workspace_id, "linear operators")
    assert len(results) == 1
    assert results[0]["source_artifact_id"] == source_id


def test_attachment_search_query_and_limit_are_workspace_scoped(database: Database) -> None:
    workspace_id = ensure_default_workspace(database)
    _set_attachment_index_permission(database, workspace_id, True)
    _seed_extracted_asset(database, workspace_id)

    assert search_attachments(database, workspace_id, "not-in-the-document") == []
    assert search_attachments(database, "different-workspace", "quantum") == []
    assert search_attachments(database, workspace_id, "quantum", limit=1)[0]["file_name"] == "quantum-notes.txt"

def test_message_and_attachment_index_permissions_are_independent(database: Database) -> None:
    workspace_id = ensure_default_workspace(database)
    record_user_permissions(
        database,
        workspace_id,
        "chatgpt",
        allow_store=True,
        allow_index=True,
        allow_attachment_index=False,
        allow_derive=False,
        allow_strategy_analysis=False,
        allow_cross_provider_transfer=False,
    )
    source_id, _ = _seed_extracted_asset(database, workspace_id)

    assert search_attachments(database, workspace_id, "quantum eigenvalues") == []
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM attachments_fts").fetchone()[0] == 0
        policy = connection.execute(
            "SELECT allow_index,allow_attachment_index FROM provider_policies WHERE workspace_id=? AND provider='chatgpt'",
            (workspace_id,),
        ).fetchone()
        assert policy["allow_index"] == 1
        assert policy["allow_attachment_index"] == 0

    record_user_permissions(
        database,
        workspace_id,
        "chatgpt",
        allow_store=True,
        allow_index=False,
        allow_attachment_index=True,
        allow_derive=False,
        allow_strategy_analysis=False,
        allow_cross_provider_transfer=False,
    )
    results = search_attachments(database, workspace_id, "quantum eigenvalues")
    assert len(results) == 1
    assert results[0]["source_artifact_id"] == source_id
    with database.connect() as connection:
        policy = connection.execute(
            "SELECT allow_index,allow_attachment_index FROM provider_policies WHERE workspace_id=? AND provider='chatgpt'",
            (workspace_id,),
        ).fetchone()
        assert policy["allow_index"] == 0
        assert policy["allow_attachment_index"] == 1
