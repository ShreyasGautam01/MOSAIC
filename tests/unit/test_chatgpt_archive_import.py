from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace, get_conversation
from mosaic.services import chatgpt_archive_import as importer


def _conversation(
    conversation_id: str,
    *,
    duplicate_message_ids: bool = False,
) -> dict:
    first_id = "repeated-message-id" if duplicate_message_ids else f"{conversation_id}-m1"
    second_id = "repeated-message-id" if duplicate_message_ids else f"{conversation_id}-m2"
    return {
        "id": conversation_id,
        "title": f"Conversation {conversation_id}",
        "create_time": 1_700_000_000,
        "update_time": 1_700_000_030,
        "mapping": {
            "root": {"id": "root", "parent": None, "children": ["node-a"], "message": None},
            "node-a": {
                "id": "node-a",
                "parent": "root",
                "children": ["node-b"],
                "message": {
                    "id": first_id,
                    "author": {"role": "user"},
                    "create_time": 1_700_000_001,
                    "content": {"content_type": "text", "parts": ["Parent message"]},
                    "metadata": {},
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
                    "content": {"content_type": "text", "parts": ["Child message"]},
                    "metadata": {},
                },
            },
        },
    }


def _empty_conversation() -> dict:
    return {
        "id": "empty-conversation",
        "title": "Conversation shell without messages",
        "create_time": 1_700_000_100,
        "update_time": 1_700_000_130,
        "mapping": {
            "root": {"id": "root", "parent": None, "children": [], "message": None}
        },
    }


def _make_archive(path: Path, *, include_empty: bool = False) -> None:
    second_batch = [_conversation("conversation-2")]
    if include_empty:
        second_batch.append(_empty_conversation())
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "conversations-000.json",
            json.dumps([_conversation("conversation-1", duplicate_message_ids=True)]),
        )
        archive.writestr(
            "conversations-001.json",
            json.dumps(second_batch),
        )


def _setup(
    tmp_path: Path, *, include_empty: bool = False
) -> tuple[Database, Settings, str, Path]:
    data_dir = tmp_path / "mosaic-data"
    settings = Settings(data_dir=data_dir)
    database = Database(data_dir / "mosaic.sqlite3")
    database.migrate()
    workspace_id = ensure_default_workspace(database)
    archive = tmp_path / "chatgpt-export.zip"
    _make_archive(archive, include_empty=include_empty)
    return database, settings, workspace_id, archive


def _run(database, settings, workspace_id, archive, **kwargs):
    return importer.execute_chatgpt_archive_import(
        database,
        settings,
        workspace_id=workspace_id,
        archive_path=archive,
        confirm_local_storage=True,
        **kwargs,
    )


def test_imports_split_conversation_files_in_separate_batches(tmp_path) -> None:
    database, settings, workspace_id, archive = _setup(tmp_path)
    committed: list[tuple[str, int, int]] = []

    outcome = _run(
        database,
        settings,
        workspace_id,
        archive,
        progress_callback=lambda entry, completed, total: committed.append(
            (entry, completed, total)
        ),
    )

    assert outcome.conversation_count == 2
    assert outcome.message_count == 4
    assert outcome.warning_count == 0
    assert not outcome.duplicate
    assert len(committed) == 2
    assert committed[-1][1:] == (2, 2)

    with database.connect() as connection:
        source = connection.execute(
            "SELECT parse_status,byte_size FROM source_artifacts WHERE id=?",
            (outcome.source_artifact_id,),
        ).fetchone()
        job = connection.execute(
            "SELECT status,progress FROM processing_jobs WHERE id=?",
            (outcome.job_id,),
        ).fetchone()
        assert source["parse_status"] == "complete"
        assert source["byte_size"] == archive.stat().st_size
        assert job["status"] == "completed"
        assert job["progress"] == 1.0

        repeated = connection.execute(
            """SELECT id FROM conversations
               WHERE source_artifact_id=? AND provider_conversation_id='conversation-1'""",
            (outcome.source_artifact_id,),
        ).fetchone()
        assert repeated is not None

    conversation = get_conversation(database, repeated["id"])
    messages = conversation["messages"]
    assert len(messages) == 2
    assert messages[0]["provider_message_id"] == messages[1]["provider_message_id"]
    assert messages[1]["parent_message_id"] == messages[0]["id"]



def test_parser_preserves_empty_mapping_conversation_metadata() -> None:
    from mosaic.importers.chatgpt import parse_chatgpt_json

    parsed, warnings = parse_chatgpt_json(
        json.dumps([_empty_conversation()]).encode("utf-8")
    )

    assert warnings == []
    assert len(parsed) == 1
    assert parsed[0].provider_conversation_id == "empty-conversation"
    assert parsed[0].title == "Conversation shell without messages"
    assert parsed[0].messages == []


def test_completed_partial_import_is_repaired_after_parser_version_bump(
    tmp_path, monkeypatch
) -> None:
    database, settings, workspace_id, archive = _setup(tmp_path, include_empty=True)
    current_parser = importer.parse_chatgpt_json

    # Simulate the previous parser: it retained the two populated conversations but
    # skipped the empty conversation shell, leaving the source marked partial.
    def legacy_parser(payload: bytes):
        conversations, warnings = current_parser(payload)
        retained = [
            conversation
            for conversation in conversations
            if conversation.provider_conversation_id != "empty-conversation"
        ]
        if len(retained) != len(conversations):
            warnings = [*warnings, "Conversation entry 1 was skipped: Conversation contains no parseable messages"]
        return retained, warnings

    monkeypatch.setattr(importer, "parse_chatgpt_json", legacy_parser)
    first = _run(database, settings, workspace_id, archive)

    assert first.conversation_count == 2
    assert first.message_count == 4
    assert first.warning_count == 1

    # Model a database created by the previous parser release.
    with database.transaction() as connection:
        connection.execute(
            "UPDATE source_artifacts SET parser_version='0.2.0' WHERE id=?",
            (first.source_artifact_id,),
        )

    monkeypatch.setattr(importer, "parse_chatgpt_json", current_parser)
    repaired = _run(database, settings, workspace_id, archive)

    assert not repaired.duplicate
    assert not repaired.resumed
    assert repaired.source_artifact_id == first.source_artifact_id
    assert repaired.conversation_count == 3
    assert repaired.message_count == 4
    assert repaired.warning_count == 0

    with database.connect() as connection:
        source = connection.execute(
            "SELECT parse_status,parser_version FROM source_artifacts WHERE id=?",
            (repaired.source_artifact_id,),
        ).fetchone()
        counts = connection.execute(
            """SELECT COUNT(DISTINCT c.id) AS conversations,COUNT(m.id) AS messages
               FROM conversations c
               LEFT JOIN messages m ON m.conversation_id=c.id
               WHERE c.source_artifact_id=?""",
            (repaired.source_artifact_id,),
        ).fetchone()
        empty = connection.execute(
            """SELECT c.id,COUNT(m.id) AS message_count
               FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id
               WHERE c.source_artifact_id=? AND c.provider_conversation_id='empty-conversation'
               GROUP BY c.id""",
            (repaired.source_artifact_id,),
        ).fetchone()

    assert source["parse_status"] == "complete"
    assert source["parser_version"] == "0.3.0"
    assert counts["conversations"] == 3
    assert counts["messages"] == 4
    assert empty is not None
    assert empty["message_count"] == 0

    third = _run(database, settings, workspace_id, archive)
    assert third.duplicate
    assert third.conversation_count == 3
    assert third.message_count == 4

def test_rerunning_resumes_after_last_committed_batch_without_duplicates(
    tmp_path, monkeypatch
) -> None:
    database, settings, workspace_id, archive = _setup(tmp_path)
    original_persist = importer.persist_chatgpt_archive_batch
    failed_once = False

    def fail_second_batch(*args, **kwargs):
        nonlocal failed_once
        if kwargs["expected_entry_index"] == 1 and not failed_once:
            failed_once = True
            raise RuntimeError("synthetic interruption")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(importer, "persist_chatgpt_archive_batch", fail_second_batch)

    with pytest.raises(importer.ChatGPTArchiveImportError, match="Rerun the same command"):
        _run(database, settings, workspace_id, archive)

    with database.connect() as connection:
        counts = connection.execute(
            """SELECT COUNT(DISTINCT c.id) AS conversations,COUNT(m.id) AS messages
               FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id
               WHERE c.source_artifact_id IN (
                   SELECT id FROM source_artifacts WHERE workspace_id=?
               )""",
            (workspace_id,),
        ).fetchone()
        assert counts["conversations"] == 1
        assert counts["messages"] == 2

    monkeypatch.setattr(importer, "persist_chatgpt_archive_batch", original_persist)
    outcome = _run(database, settings, workspace_id, archive)

    assert outcome.resumed
    assert outcome.conversation_count == 2
    assert outcome.message_count == 4

    with database.connect() as connection:
        counts = connection.execute(
            """SELECT COUNT(DISTINCT c.id) AS conversations,COUNT(m.id) AS messages
               FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id
               WHERE c.source_artifact_id=?""",
            (outcome.source_artifact_id,),
        ).fetchone()
        assert counts["conversations"] == 2
        assert counts["messages"] == 4


def test_completed_source_is_detected_as_duplicate(tmp_path) -> None:
    database, settings, workspace_id, archive = _setup(tmp_path)

    first = _run(database, settings, workspace_id, archive)
    second = _run(database, settings, workspace_id, archive)

    assert second.duplicate
    assert second.source_artifact_id == first.source_artifact_id
    assert second.conversation_count == first.conversation_count
    assert second.message_count == first.message_count
    with database.connect() as connection:
        count = connection.execute("SELECT COUNT(*) FROM source_artifacts").fetchone()[0]
        assert count == 1


def test_requires_explicit_local_storage_confirmation(tmp_path) -> None:
    database, settings, workspace_id, archive = _setup(tmp_path)

    with pytest.raises(importer.ChatGPTArchiveImportError, match="Explicit local-storage"):
        importer.execute_chatgpt_archive_import(
            database,
            settings,
            workspace_id=workspace_id,
            archive_path=archive,
            confirm_local_storage=False,
        )


def test_import_retains_original_archive_as_managed_source(tmp_path) -> None:
    database, settings, workspace_id, archive = _setup(tmp_path)

    outcome = _run(database, settings, workspace_id, archive)

    with database.connect() as connection:
        row = connection.execute(
            "SELECT storage_relpath FROM source_artifacts WHERE id=?",
            (outcome.source_artifact_id,),
        ).fetchone()
    stored = settings.data_dir / row["storage_relpath"]
    assert stored.is_file()
    assert stored.read_bytes() == archive.read_bytes()
