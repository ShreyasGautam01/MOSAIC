"""Resolve ChatGPT attachment references against imported messages and assets."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.importers.preflight import PreflightLimits, scan_chatgpt_archive
from mosaic.repositories import (
    get_chatgpt_archive_source,
    get_chatgpt_attachment_relationship_indexes,
    persist_chatgpt_attachment_references,
)

RESOLVER_VERSION = "0.1.0"
_ASSET_TOKEN = re.compile(r"file[-_][A-Za-z0-9_-]+(?:\.dat)?")
_POINTER_KEYS = {
    "asset_pointer",
    "audio_asset_pointer",
    "video_container_asset_pointer",
    "frames_asset_pointers",
    "file_id",
    "file_name",
    "filename",
}


class ChatGPTAttachmentRelationshipError(RuntimeError):
    """The attachment references could not be resolved safely."""


@dataclass(frozen=True, slots=True)
class ChatGPTAttachmentRelationshipOutcome:
    source_artifact_id: str
    total_references: int
    message_pointer_references: int
    library_origin_references: int
    assets_resolved: int
    assets_not_found: int
    assets_ambiguous: int
    messages_resolved: int
    conversations_only: int
    conversations_not_found: int
    conversations_ambiguous: int
    messages_not_found: int
    messages_ambiguous: int


def _normalise_asset_key(value: str) -> str:
    key = PurePosixPath(value.replace("\\", "/")).name
    if key.startswith(("file-", "file_")) and not key.lower().endswith(".dat"):
        key += ".dat"
    return key


def _reference_key(identity: dict[str, Any]) -> str:
    encoded = json.dumps(
        identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _safe_source_path(settings: Settings, storage_relpath: str | None) -> Path:
    if not storage_relpath:
        raise ChatGPTAttachmentRelationshipError("The source artifact has no managed archive path.")
    try:
        data_root = settings.data_dir.expanduser().resolve(strict=True)
        archive_path = (data_root / storage_relpath).resolve(strict=True)
        archive_path.relative_to(data_root)
    except (OSError, ValueError) as exc:
        raise ChatGPTAttachmentRelationshipError(
            "The managed archive path is missing or escapes the MOSAIC data directory."
        ) from exc
    if not archive_path.is_file():
        raise ChatGPTAttachmentRelationshipError("The managed source archive is not a regular file.")
    return archive_path


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(8 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _read_json_entry(
    archive: zipfile.ZipFile,
    entries: dict[str, zipfile.ZipInfo],
    name: str,
    *,
    max_bytes: int,
) -> Any:
    info = entries.get(name)
    if info is None:
        raise ChatGPTAttachmentRelationshipError(
            f"Conversation entry '{name}' is missing from the retained archive."
        )
    if info.file_size > max_bytes:
        raise ChatGPTAttachmentRelationshipError(
            f"Conversation entry '{name}' exceeds the JSON inspection limit."
        )
    try:
        with archive.open(info) as raw:
            with io.TextIOWrapper(raw, encoding="utf-8-sig") as stream:
                return json.load(stream)
    except (UnicodeDecodeError, json.JSONDecodeError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ChatGPTAttachmentRelationshipError(
            f"Conversation entry '{name}' could not be read as valid JSON."
        ) from exc


def _conversation_items(value: Any, entry_path: str) -> list[dict[str, Any]]:
    if isinstance(value, dict) and isinstance(value.get("conversations"), list):
        value = value["conversations"]
    elif isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        raise ChatGPTAttachmentRelationshipError(
            f"Conversation entry '{entry_path}' has an unexpected structure."
        )
    return [item for item in value if isinstance(item, dict)]


def _pointer_occurrences(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Return file-token occurrences with their structural field paths."""
    found: list[dict[str, Any]] = []

    def visit(
        value: Any,
        *,
        path: str,
        depth: int,
        include_names: bool,
    ) -> None:
        if depth > 8:
            return
        if isinstance(value, str):
            if include_names:
                for token_index, match in enumerate(_ASSET_TOKEN.finditer(value)):
                    found.append({
                        "raw_reference": match.group(0),
                        "pointer_value": value,
                        "pointer_field_path": path,
                        "token_index": token_index,
                    })
            return
        if isinstance(value, list):
            for index, item in enumerate(value[:2_000]):
                visit(
                    item,
                    path=f"{path}[{index}]",
                    depth=depth + 1,
                    include_names=include_names,
                )
            return
        if not isinstance(value, dict):
            return
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else key
            if key in _POINTER_KEYS:
                visit(child, path=child_path, depth=depth + 1, include_names=True)
            elif key == "attachments":
                visit(child, path=child_path, depth=depth + 1, include_names=True)
            elif key in {"content", "parts"}:
                visit(child, path=child_path, depth=depth + 1, include_names=False)
            elif isinstance(child, (dict, list)):
                visit(
                    child,
                    path=child_path,
                    depth=depth + 1,
                    include_names=include_names,
                )

    metadata = message.get("metadata")
    if isinstance(metadata, dict) and metadata.get("attachments") is not None:
        visit(
            metadata["attachments"],
            path="metadata.attachments",
            depth=0,
            include_names=True,
        )

    content = message.get("content")
    if isinstance(content, dict):
        visit(content, path="content", depth=0, include_names=False)

    if message.get("attachments") is not None:
        visit(
            message["attachments"],
            path="attachments",
            depth=0,
            include_names=True,
        )
    return found


def _conversation_resolution(
    provider_conversation_id: str | None,
    conversations_by_provider: dict[str, list[dict[str, Any]]],
) -> tuple[str | None, str]:
    if not provider_conversation_id:
        return None, "conversation_not_found"
    candidates = conversations_by_provider.get(provider_conversation_id, [])
    if len(candidates) == 1:
        return str(candidates[0]["id"]), "resolved"
    if len(candidates) > 1:
        return None, "conversation_ambiguous"
    return None, "conversation_not_found"


def _message_resolution(
    *,
    conversation_id: str | None,
    node_id: str | None,
    provider_message_id: str | None,
    messages_by_conversation: dict[str, dict[str, dict[str, list[dict[str, Any]]]]],
) -> tuple[str | None, str]:
    if conversation_id is None:
        return None, "conversation_not_found"
    indexes = messages_by_conversation.get(conversation_id, {"node": {}, "provider": {}})
    if node_id is not None:
        candidates = indexes["node"].get(node_id, [])
    elif provider_message_id is not None:
        candidates = indexes["provider"].get(provider_message_id, [])
    else:
        return None, "message_not_found"

    if len(candidates) == 1:
        return str(candidates[0]["id"]), "resolved"
    if len(candidates) > 1:
        return None, "message_ambiguous"
    return None, "message_not_found"


def _library_origin_resolution(
    metadata: dict[str, Any],
    *,
    conversations_by_provider: dict[str, list[dict[str, Any]]],
    raw_message_ids_by_conversation: dict[str, dict[str, list[dict[str, Any]]]],
    messages_by_provider: dict[str, list[dict[str, Any]]],
) -> tuple[str | None, str | None, str | None, str]:
    """Resolve export-origin IDs using the unmodified provider IDs from source JSON."""
    thread_id = (
        str(metadata["origination_thread_id"])
        if metadata.get("origination_thread_id") else None
    )
    message_id = (
        str(metadata["origination_message_id"])
        if metadata.get("origination_message_id") else None
    )

    conversation_id: str | None = None
    provider_conversation_id = thread_id
    if thread_id:
        conversation_id, conversation_status = _conversation_resolution(
            thread_id, conversations_by_provider
        )
        if conversation_status != "resolved":
            return None, None, provider_conversation_id, conversation_status
    elif message_id:
        # A message ID without a thread ID is usable only if it identifies exactly
        # one raw source message across the entire archive.
        candidates = [
            candidate
            for by_message_id in raw_message_ids_by_conversation.values()
            for candidate in by_message_id.get(message_id, [])
        ]
        if len(candidates) == 1:
            candidate = candidates[0]
            conversation_id = str(candidate["conversation_id"])
            provider_conversation_id = str(candidate["provider_conversation_id"])
        elif len(candidates) > 1:
            return None, None, None, "message_ambiguous"
        else:
            fallback = messages_by_provider.get(message_id, [])
            if len(fallback) == 1:
                conversation_id = str(fallback[0]["conversation_id"])
                provider_conversation_id = str(fallback[0]["provider_conversation_id"])
            elif len(fallback) > 1:
                return None, None, None, "message_ambiguous"
            else:
                return None, None, None, "message_not_found"
    else:
        return None, None, provider_conversation_id, "conversation_not_found"

    if message_id is None:
        return conversation_id, None, provider_conversation_id, "conversation_only"

    candidates = raw_message_ids_by_conversation.get(conversation_id, {}).get(message_id, [])
    if len(candidates) == 1:
        return conversation_id, str(candidates[0]["id"]), provider_conversation_id, "resolved"
    if len(candidates) > 1:
        return conversation_id, None, provider_conversation_id, "message_ambiguous"

    # Older or alternate flat parsers may have normalised an ID. Only use the
    # imported index as a fallback when the raw-ID index contains no occurrence.
    imported_candidates = messages_by_provider.get(message_id, [])
    imported_candidates = [
        item for item in imported_candidates
        if str(item["conversation_id"]) == conversation_id
    ]
    if len(imported_candidates) == 1:
        return conversation_id, str(imported_candidates[0]["id"]), provider_conversation_id, "resolved"
    if len(imported_candidates) > 1:
        return conversation_id, None, provider_conversation_id, "message_ambiguous"
    return conversation_id, None, provider_conversation_id, "message_not_found"


def resolve_chatgpt_attachment_relationships(
    database: Database,
    settings: Settings,
    *,
    workspace_id: str,
    source_artifact_id: str,
    confirm_linking: bool,
    limits: PreflightLimits | None = None,
) -> ChatGPTAttachmentRelationshipOutcome:
    """Resolve raw message pointers and library origin IDs without guessing."""
    if not confirm_linking:
        raise ChatGPTAttachmentRelationshipError(
            "Explicit confirmation is required; pass --confirm-linking."
        )

    source = get_chatgpt_archive_source(
        database, workspace_id=workspace_id, source_artifact_id=source_artifact_id
    )
    if source is None:
        raise ChatGPTAttachmentRelationshipError(
            "The requested source artifact was not found in the selected workspace."
        )
    if source["provider"] != "chatgpt" or source["source_type"] != "archive":
        raise ChatGPTAttachmentRelationshipError("Only ChatGPT archive sources are supported.")
    if source["parse_status"] not in {"complete", "partial"}:
        raise ChatGPTAttachmentRelationshipError(
            "The source conversation import must complete before relationships are resolved."
        )
    if not isinstance(source["metadata"], dict) or not source["metadata"].get("attachment_catalog"):
        raise ChatGPTAttachmentRelationshipError(
            "The attachment catalog is missing. Run mosaic-catalog-chatgpt-attachments first."
        )

    archive_path = _safe_source_path(settings, source.get("storage_relpath"))
    expected_sha256 = source.get("sha256")
    if not expected_sha256 or _hash_file(archive_path) != expected_sha256:
        raise ChatGPTAttachmentRelationshipError(
            "The retained source archive failed its SHA-256 integrity check; linking stopped."
        )

    try:
        preflight = scan_chatgpt_archive(archive_path, limits=limits, hash_assets=False)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise ChatGPTAttachmentRelationshipError(
            f"The retained source archive failed safety preflight: {exc}"
        ) from exc
    if not preflight.safe_to_continue:
        raise ChatGPTAttachmentRelationshipError(
            "The retained source archive contains a blocking preflight issue."
        )

    indexes = get_chatgpt_attachment_relationship_indexes(
        database, workspace_id=workspace_id, source_artifact_id=source_artifact_id
    )
    assets_by_key: dict[str, list[dict[str, Any]]] = {}
    for asset in indexes["assets"]:
        assets_by_key.setdefault(str(asset["asset_key"]), []).append(asset)

    conversations_by_provider: dict[str, list[dict[str, Any]]] = {}
    conversations_by_id: dict[str, dict[str, Any]] = {}
    for conversation in indexes["conversations"]:
        conversations_by_id[str(conversation["id"])] = conversation
        provider_id = conversation.get("provider_conversation_id")
        if provider_id:
            conversations_by_provider.setdefault(str(provider_id), []).append(conversation)

    messages_by_conversation: dict[
        str, dict[str, dict[str, list[dict[str, Any]]]]
    ] = {}
    messages_by_provider: dict[str, list[dict[str, Any]]] = {}
    for message in indexes["messages"]:
        conversation_id = str(message["conversation_id"])
        messages_by_conversation.setdefault(
            conversation_id, {"node": {}, "provider": {}}
        )
        metadata = message.get("metadata") or {}
        node_id = metadata.get("node_id")
        if node_id is not None:
            messages_by_conversation[conversation_id]["node"].setdefault(
                str(node_id), []
            ).append(message)
        provider_id = message.get("provider_message_id")
        if provider_id:
            provider_key = str(provider_id)
            messages_by_conversation[conversation_id]["provider"].setdefault(
                provider_key, []
            ).append(message)
            messages_by_provider.setdefault(provider_key, []).append(message)

    for message in indexes["messages"]:
        message["provider_conversation_id"] = conversations_by_id[
            str(message["conversation_id"])
        ].get("provider_conversation_id")

    references: list[dict[str, Any]] = []
    raw_message_ids_by_conversation: dict[str, dict[str, list[dict[str, Any]]]] = {}
    active_limits = limits or PreflightLimits()
    try:
        with zipfile.ZipFile(archive_path) as archive:
            entries = {
                PurePosixPath(info.filename).as_posix(): info
                for info in archive.infolist()
                if not info.is_dir()
            }
            for file_summary in preflight.conversation_files:
                entry_path = file_summary.archive_path
                payload = _read_json_entry(
                    archive,
                    entries,
                    entry_path,
                    max_bytes=active_limits.max_metadata_json_bytes,
                )
                conversations = _conversation_items(payload, entry_path)
                for conversation_index, raw_conversation in enumerate(conversations):
                    provider_conversation_id = raw_conversation.get("id") or raw_conversation.get(
                        "conversation_id"
                    )
                    provider_conversation_id = (
                        str(provider_conversation_id) if provider_conversation_id else None
                    )
                    conversation_id, conversation_status = _conversation_resolution(
                        provider_conversation_id, conversations_by_provider
                    )

                    mapping = raw_conversation.get("mapping")
                    is_mapping_format = isinstance(mapping, dict)
                    if is_mapping_format:
                        raw_messages = [
                            (str(node_id), node.get("message"), None)
                            for node_id, node in mapping.items()
                            if isinstance(node, dict) and isinstance(node.get("message"), dict)
                        ]
                    elif isinstance(raw_conversation.get("messages"), list):
                        raw_messages = [
                            (None, message, source_index)
                            for source_index, message in enumerate(raw_conversation["messages"])
                            if isinstance(message, dict)
                        ]
                    else:
                        raw_messages = []

                    flat_seen_provider_ids: set[str] = set()
                    for node_id_value, raw_message, source_index in raw_messages:
                        node_id = str(node_id_value) if node_id_value is not None else None
                        original_provider_id = (
                            str(raw_message["id"]) if raw_message.get("id") else None
                        )
                        if is_mapping_format:
                            provider_message_id = original_provider_id or str(node_id)
                        else:
                            flat_index = int(source_index)
                            provider_message_id = original_provider_id or f"message-{flat_index}"
                            if provider_message_id in flat_seen_provider_ids:
                                provider_message_id = f"{provider_message_id}-{flat_index}"
                            flat_seen_provider_ids.add(provider_message_id)

                        message_id, message_status = _message_resolution(
                            conversation_id=conversation_id,
                            node_id=node_id,
                            provider_message_id=provider_message_id,
                            messages_by_conversation=messages_by_conversation,
                        )
                        raw_origin_id = original_provider_id or (node_id if is_mapping_format else provider_message_id)
                        if conversation_id is not None and message_id is not None and raw_origin_id:
                            raw_message_ids_by_conversation.setdefault(
                                conversation_id, {}
                            ).setdefault(raw_origin_id, []).append({
                                "id": message_id,
                                "conversation_id": conversation_id,
                                "provider_conversation_id": provider_conversation_id,
                                "provider_message_id": provider_message_id,
                                "raw_provider_message_id": raw_origin_id,
                                "node_id": node_id,
                            })
                        if conversation_status != "resolved":
                            message_status = conversation_status

                        for pointer in _pointer_occurrences(raw_message):
                            raw_reference = str(pointer["raw_reference"])
                            normalized_key = _normalise_asset_key(raw_reference)
                            candidates = assets_by_key.get(normalized_key, [])
                            asset_id: str | None = None
                            if len(candidates) == 1:
                                asset_id = str(candidates[0]["id"])
                                asset_status = "resolved"
                            elif len(candidates) > 1:
                                asset_status = "asset_ambiguous"
                            else:
                                asset_status = "asset_not_found"

                            identity = {
                                "reference_type": "message_pointer",
                                "archive_entry_path": entry_path,
                                "conversation_index": conversation_index,
                                "provider_conversation_id": provider_conversation_id,
                                "node_id": node_id,
                                "provider_message_id": provider_message_id,
                                "pointer_field_path": pointer["pointer_field_path"],
                                "raw_reference": raw_reference,
                                "token_index": pointer["token_index"],
                            }
                            references.append({
                                "reference_key": _reference_key(identity),
                                "reference_type": "message_pointer",
                                "asset_id": asset_id,
                                "metadata_id": None,
                                "conversation_id": conversation_id,
                                "message_id": message_id,
                                "provider_conversation_id": provider_conversation_id,
                                "provider_message_id": provider_message_id,
                                "archive_entry_path": entry_path,
                                "raw_reference": raw_reference,
                                "normalized_asset_key": normalized_key,
                                "asset_resolution_status": asset_status,
                                "message_resolution_status": message_status,
                                "evidence": {
                                    **identity,
                                    "pointer_value": pointer["pointer_value"],
                                },
                            })
    except ChatGPTAttachmentRelationshipError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ChatGPTAttachmentRelationshipError(
            "The source archive could not be scanned for message attachment references."
        ) from exc

    for metadata in indexes["metadata"]:
        thread_id = metadata.get("origination_thread_id")
        message_provider_id = metadata.get("origination_message_id")
        if not thread_id and not message_provider_id:
            continue

        conversation_id, message_id, resolved_thread_id, message_status = (
            _library_origin_resolution(
                metadata,
                conversations_by_provider=conversations_by_provider,
                raw_message_ids_by_conversation=raw_message_ids_by_conversation,
                messages_by_provider=messages_by_provider,
            )
        )
        asset_id = str(metadata["asset_id"]) if metadata.get("asset_id") else None
        if metadata["asset_match_status"] == "ambiguous":
            asset_status = "asset_ambiguous"
        elif asset_id is not None and metadata["asset_match_status"] == "matched":
            asset_status = "resolved"
        else:
            asset_status = "asset_not_found"

        raw_reference = str(
            metadata.get("provider_file_id")
            or metadata.get("file_name")
            or f"library-record-{metadata['record_index']}"
        )
        normalized_key = (
            _normalise_asset_key(str(metadata["provider_file_id"]))
            if metadata.get("provider_file_id")
            else None
        )
        identity = {
            "reference_type": "library_origin",
            "metadata_id": metadata["id"],
            "provider_conversation_id": str(thread_id) if thread_id else resolved_thread_id,
            "provider_message_id": str(message_provider_id) if message_provider_id else None,
            "raw_reference": raw_reference,
        }
        references.append({
            "reference_key": _reference_key(identity),
            "reference_type": "library_origin",
            "asset_id": asset_id,
            "metadata_id": str(metadata["id"]),
            "conversation_id": conversation_id,
            "message_id": message_id,
            "provider_conversation_id": str(thread_id) if thread_id else resolved_thread_id,
            "provider_message_id": str(message_provider_id) if message_provider_id else None,
            "archive_entry_path": None,
            "raw_reference": raw_reference,
            "normalized_asset_key": normalized_key,
            "asset_resolution_status": asset_status,
            "message_resolution_status": message_status,
            "evidence": {
                **identity,
                "record_index": metadata["record_index"],
                "file_name": metadata.get("file_name"),
                "asset_match_status": metadata["asset_match_status"],
            },
        })

    counts = persist_chatgpt_attachment_references(
        database,
        workspace_id=workspace_id,
        source_artifact_id=source_artifact_id,
        references=references,
        resolver_version=RESOLVER_VERSION,
    )
    return ChatGPTAttachmentRelationshipOutcome(
        source_artifact_id=source_artifact_id,
        total_references=counts["total"],
        message_pointer_references=counts["message_pointers"],
        library_origin_references=counts["library_origins"],
        assets_resolved=counts["assets_resolved"],
        assets_not_found=counts["assets_not_found"],
        assets_ambiguous=counts["assets_ambiguous"],
        messages_resolved=counts["messages_resolved"],
        conversations_only=counts["conversations_only"],
        conversations_not_found=counts["conversations_not_found"],
        conversations_ambiguous=counts["conversations_ambiguous"],
        messages_not_found=counts["messages_not_found"],
        messages_ambiguous=counts["messages_ambiguous"],
    )
