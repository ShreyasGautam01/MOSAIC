from __future__ import annotations

import hashlib
import json
import zipfile

import pytest

from mosaic.importers.preflight import (
    ArchivePreflightError,
    PreflightLimits,
    scan_chatgpt_archive,
)


def _conversation(conversation_id: str, message_id: str, pointer: str) -> dict:
    return {
        "id": conversation_id,
        "title": "Synthetic conversation",
        "mapping": {
            "node-1": {
                "parent": None,
                "message": {
                    "id": message_id,
                    "author": {"role": "user"},
                    "content": {
                        "content_type": "multimodal_text",
                        "parts": [
                            "A synthetic prompt",
                            {"asset_pointer": pointer, "content_type": "image"},
                        ],
                    },
                    "metadata": {"attachments": [{"file_id": pointer}]},
                },
            }
        },
    }


def _write_fixture(path, *, unsafe_name: str | None = None) -> None:
    conversations_1 = [_conversation("conversation-1", "message-1", "file-a")]
    conversations_2 = [_conversation("conversation-2", "message-2", "file-b")]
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
            "is_visible": True,
        },
    ]
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("conversations-000.json", json.dumps(conversations_1))
        archive.writestr("conversations-001.json", json.dumps(conversations_2))
        archive.writestr("conversation_asset_file_names.json", json.dumps(asset_map))
        archive.writestr("library_files.json", json.dumps(library))
        archive.writestr(
            "export_manifest.json",
            json.dumps({"export_files": ["one", "two"], "logical_files": {"a": {}, "b": {}}}),
        )
        archive.writestr(
            "sites/export_manifest.json",
            json.dumps({"artifacts": [], "inventory_warnings": [], "omissions": []}),
        )
        archive.writestr("file-a.dat", b"same attachment bytes")
        archive.writestr("file-b.dat", b"same attachment bytes")
        if unsafe_name:
            archive.writestr(unsafe_name, b"unsafe")


def test_scans_numbered_conversation_files_and_relationships(tmp_path) -> None:
    archive_path = tmp_path / "export.zip"
    _write_fixture(archive_path)

    report = scan_chatgpt_archive(archive_path)

    assert report.safe_to_continue
    assert report.conversation_count == 2
    assert report.unique_conversation_ids == 2
    assert report.message_count == 2
    assert report.unique_message_ids == 2
    assert len(report.conversation_files) == 2
    assert report.dat_asset_count == 2
    assert report.mapped_asset_count == 2
    assert report.unmapped_asset_count == 0
    assert report.library_record_count == 2
    assert report.relationships.thread_ids_matching_conversations == 1
    assert report.relationships.message_ids_matching_messages == 1
    assert report.relationships.file_ids_matching_assets == 2
    assert report.relationships.original_names_matching_asset_map == 2
    assert report.relationships.message_asset_pointers_matching_assets == 2
    assert report.export_manifest_file_count == 2
    assert report.logical_manifest_file_count == 2


def test_hash_assets_finds_exact_duplicate_content(tmp_path) -> None:
    archive_path = tmp_path / "export.zip"
    _write_fixture(archive_path)

    report = scan_chatgpt_archive(archive_path, hash_assets=True)

    assert report.asset_hashes_computed
    assert len(report.duplicate_asset_groups) == 1
    group = report.duplicate_asset_groups[0]
    assert group.sha256 == hashlib.sha256(b"same attachment bytes").hexdigest()
    assert len(group.archive_paths) == 2


def test_scanner_does_not_extract_archive_entries(tmp_path) -> None:
    archive_path = tmp_path / "export.zip"
    _write_fixture(archive_path)

    scan_chatgpt_archive(archive_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == ["export.zip"]


def test_rejects_path_traversal(tmp_path) -> None:
    archive_path = tmp_path / "export.zip"
    _write_fixture(archive_path, unsafe_name="../escape.txt")

    with pytest.raises(ArchivePreflightError, match="unsafe entry path"):
        scan_chatgpt_archive(archive_path)


def test_rejects_archive_over_total_uncompressed_limit(tmp_path) -> None:
    archive_path = tmp_path / "export.zip"
    _write_fixture(archive_path)

    with pytest.raises(ArchivePreflightError, match="total uncompressed-size"):
        scan_chatgpt_archive(
            archive_path,
            limits=PreflightLimits(max_total_uncompressed_bytes=10),
        )


def test_rejects_non_zip_input(tmp_path) -> None:
    bad_path = tmp_path / "not-a-zip.zip"
    bad_path.write_text("not a zip", encoding="utf-8")

    with pytest.raises(ArchivePreflightError, match="not a readable ZIP"):
        scan_chatgpt_archive(bad_path)


def test_rejects_archive_without_conversation_json(tmp_path) -> None:
    archive_path = tmp_path / "not-chatgpt.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("readme.txt", "not a conversation export")

    with pytest.raises(ArchivePreflightError, match="No conversations"):
        scan_chatgpt_archive(archive_path)
