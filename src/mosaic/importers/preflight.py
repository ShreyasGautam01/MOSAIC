"""Read-only inventory and safety preflight for ChatGPT export archives.

The scanner reads ZIP metadata and selected JSON manifests. It never extracts
archive entries to disk and never executes or interprets attachment contents.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import zipfile
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, TextIO


class ArchivePreflightError(ValueError):
    """The archive is malformed or violates a hard preflight safety limit."""


@dataclass(frozen=True, slots=True)
class PreflightLimits:
    max_archive_entries: int = 10_000
    max_total_uncompressed_bytes: int = 2 * 1024 * 1024 * 1024
    max_entry_bytes: int = 1024 * 1024 * 1024
    max_metadata_json_bytes: int = 128 * 1024 * 1024
    max_compression_ratio: float = 200.0
    hash_chunk_bytes: int = 8 * 1024 * 1024
    max_hash_total_bytes: int = 2 * 1024 * 1024 * 1024


@dataclass(slots=True)
class PreflightIssue:
    code: str
    severity: str
    message: str


@dataclass(slots=True)
class ConversationFileSummary:
    archive_path: str
    size_bytes: int
    conversation_count: int
    message_count: int


@dataclass(slots=True)
class AttachmentSummary:
    archive_path: str
    original_name: str | None
    extension: str
    size_bytes: int
    sha256: str | None = None


@dataclass(slots=True)
class DuplicateAssetGroup:
    sha256: str
    size_bytes: int
    archive_paths: list[str]


@dataclass(slots=True)
class RelationshipSummary:
    library_records: int = 0
    records_with_thread_id: int = 0
    thread_ids_matching_conversations: int = 0
    records_with_message_id: int = 0
    message_ids_matching_messages: int = 0
    file_ids_matching_assets: int = 0
    original_names_matching_asset_map: int = 0
    message_asset_pointer_values: int = 0
    message_asset_pointers_matching_assets: int = 0


@dataclass(slots=True)
class ArchivePreflightReport:
    archive_name: str
    archive_size_bytes: int
    zip_entry_count: int
    compressed_entry_bytes: int
    uncompressed_entry_bytes: int
    conversation_files: list[ConversationFileSummary] = field(default_factory=list)
    conversation_count: int = 0
    unique_conversation_ids: int = 0
    conversations_without_id: int = 0
    duplicate_conversation_ids: int = 0
    message_count: int = 0
    unique_message_ids: int = 0
    messages_without_id: int = 0
    duplicate_message_ids: int = 0
    dat_asset_count: int = 0
    mapped_asset_count: int = 0
    unmapped_asset_count: int = 0
    asset_extension_counts: dict[str, int] = field(default_factory=dict)
    library_extension_counts: dict[str, int] = field(default_factory=dict)
    library_artifact_type_counts: dict[str, int] = field(default_factory=dict)
    library_backing_kind_counts: dict[str, int] = field(default_factory=dict)
    library_visible_counts: dict[str, int] = field(default_factory=dict)
    library_record_count: int = 0
    asset_mapping_entry_count: int = 0
    export_manifest_file_count: int = 0
    logical_manifest_file_count: int = 0
    site_manifest_artifact_count: int = 0
    site_manifest_warning_count: int = 0
    relationships: RelationshipSummary = field(default_factory=RelationshipSummary)
    assets: list[AttachmentSummary] = field(default_factory=list)
    duplicate_asset_groups: list[DuplicateAssetGroup] = field(default_factory=list)
    asset_hashes_computed: bool = False
    issues: list[PreflightIssue] = field(default_factory=list)

    @property
    def safe_to_continue(self) -> bool:
        return not any(issue.severity == "error" for issue in self.issues)

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["safe_to_continue"] = self.safe_to_continue
        return result


_CONVERSATION_FILE = re.compile(r"^conversations(?:-\d+)?\.json$", re.IGNORECASE)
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


def _normalise_archive_path(name: str) -> str:
    return str(PurePosixPath(name.replace("\\", "/")))


def _normalise_asset_key(value: str) -> str:
    key = PurePosixPath(value.replace("\\", "/")).name
    if key.startswith(("file-", "file_")) and not key.lower().endswith(".dat"):
        key += ".dat"
    return key


def _asset_tokens(value: str) -> set[str]:
    tokens = set(_ASSET_TOKEN.findall(value))
    return {_normalise_asset_key(token) for token in tokens}


def _read_json_entry(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    limits: PreflightLimits,
) -> Any:
    if info.file_size > limits.max_metadata_json_bytes:
        raise ArchivePreflightError(
            f"Metadata entry '{info.filename}' exceeds the JSON inspection limit"
        )
    try:
        with archive.open(info) as raw:
            text_stream: TextIO = io.TextIOWrapper(raw, encoding="utf-8-sig")
            try:
                return json.load(text_stream)
            finally:
                text_stream.close()
    except (UnicodeDecodeError, json.JSONDecodeError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ArchivePreflightError(
            f"Metadata entry '{info.filename}' is not safely readable UTF-8 JSON"
        ) from exc


def _conversation_batch(value: Any, name: str) -> list[dict[str, Any]]:
    if isinstance(value, dict) and isinstance(value.get("conversations"), list):
        value = value["conversations"]
    elif isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        raise ArchivePreflightError(
            f"Conversation entry '{name}' must contain a JSON array or object"
        )
    return [item for item in value if isinstance(item, dict)]


def _iter_message_asset_values(message: dict[str, Any]) -> list[str]:
    """Collect known attachment/pointer fields, never ordinary message text."""
    found: list[str] = []

    def visit(value: Any, *, depth: int, include_names: bool) -> None:
        if depth > 8:
            return
        if isinstance(value, str):
            if include_names:
                found.append(value)
            return
        if isinstance(value, list):
            for item in value[:2_000]:
                visit(item, depth=depth + 1, include_names=include_names)
            return
        if not isinstance(value, dict):
            return
        for key, child in value.items():
            if key in _POINTER_KEYS:
                visit(child, depth=depth + 1, include_names=True)
            elif key == "attachments":
                visit(child, depth=depth + 1, include_names=True)
            elif key in {"content", "parts"}:
                visit(child, depth=depth + 1, include_names=False)
            elif isinstance(child, (dict, list)):
                visit(child, depth=depth + 1, include_names=include_names)

    metadata = message.get("metadata")
    if isinstance(metadata, dict) and metadata.get("attachments") is not None:
        visit({"attachments": metadata["attachments"]}, depth=0, include_names=False)

    content = message.get("content")
    if isinstance(content, dict):
        visit(content, depth=0, include_names=False)

    if message.get("attachments") is not None:
        visit({"attachments": message["attachments"]}, depth=0, include_names=False)
    return found


def _conversation_counts(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    limits: PreflightLimits,
    conversation_ids: set[str],
    message_ids: set[str],
    message_asset_tokens: set[str],
) -> tuple[int, int, int, int, int, int, int]:
    raw = _read_json_entry(archive, info, limits)
    conversations = _conversation_batch(raw, info.filename)
    local_messages = 0
    no_conversation_id = 0
    duplicate_conversation_ids = 0
    no_message_id = 0
    duplicate_message_ids = 0
    pointer_value_count = 0

    for conversation in conversations:
        conversation_id = conversation.get("id") or conversation.get("conversation_id")
        if conversation_id is None or str(conversation_id) == "":
            no_conversation_id += 1
        else:
            key = str(conversation_id)
            if key in conversation_ids:
                duplicate_conversation_ids += 1
            conversation_ids.add(key)

        mapping = conversation.get("mapping")
        if isinstance(mapping, dict):
            messages = (
                node.get("message")
                for node in mapping.values()
                if isinstance(node, dict)
            )
        elif isinstance(conversation.get("messages"), list):
            messages = iter(conversation["messages"])
        else:
            messages = iter(())

        for message in messages:
            if not isinstance(message, dict):
                continue
            local_messages += 1
            provider_id = message.get("id")
            if provider_id is None or str(provider_id) == "":
                no_message_id += 1
            else:
                message_key = str(provider_id)
                if message_key in message_ids:
                    duplicate_message_ids += 1
                message_ids.add(message_key)
            for value in _iter_message_asset_values(message):
                pointer_value_count += 1
                message_asset_tokens.update(_asset_tokens(value))

    return (
        len(conversations),
        local_messages,
        no_conversation_id,
        duplicate_conversation_ids,
        no_message_id,
        duplicate_message_ids,
        pointer_value_count,
    )


def _count_manifest(value: Any, key: str) -> int:
    if not isinstance(value, dict):
        return 0
    collection = value.get(key)
    if isinstance(collection, (dict, list)):
        return len(collection)
    return 0


def scan_chatgpt_archive(
    archive_path: str | Path,
    *,
    limits: PreflightLimits | None = None,
    hash_assets: bool = False,
) -> ArchivePreflightReport:
    """Inspect a ChatGPT export without extracting entries or changing the archive.

    Exact asset hashing is optional because it reads/decompresses every .dat entry.
    Hashing is bounded by max_hash_total_bytes and uses fixed-size chunks.
    """
    limits = limits or PreflightLimits()
    path = Path(archive_path).expanduser()
    if not path.is_file():
        raise ArchivePreflightError("Archive path does not identify a readable file")

    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchivePreflightError("Input is not a readable ZIP archive") from exc

    with archive:
        infos = archive.infolist()
        if len(infos) > limits.max_archive_entries:
            raise ArchivePreflightError("Archive contains too many entries")

        seen_paths: set[str] = set()
        total_uncompressed = 0
        total_compressed = 0
        for info in infos:
            normalised = _normalise_archive_path(info.filename)
            zip_path = PurePosixPath(normalised)
            if (
                not info.filename
                or zip_path.is_absolute()
                or ".." in zip_path.parts
                or (zip_path.parts and ":" in zip_path.parts[0])
                or "\x00" in info.filename
            ):
                raise ArchivePreflightError("Archive contains an unsafe entry path")
            if normalised in seen_paths:
                raise ArchivePreflightError("Archive contains duplicate normalised entry paths")
            seen_paths.add(normalised)

            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ArchivePreflightError("Archive contains a symbolic link")
            if info.flag_bits & 0x1:
                raise ArchivePreflightError("Encrypted ZIP entries are not supported")
            if info.is_dir():
                continue
            if info.file_size > limits.max_entry_bytes:
                raise ArchivePreflightError("An archive entry exceeds the size safety limit")

            total_uncompressed += info.file_size
            total_compressed += info.compress_size
            if total_uncompressed > limits.max_total_uncompressed_bytes:
                raise ArchivePreflightError("Archive exceeds the total uncompressed-size limit")
            if info.file_size and not info.compress_size:
                raise ArchivePreflightError("Archive entry has an invalid compression ratio")
            if info.compress_size:
                ratio = info.file_size / info.compress_size
                if ratio > limits.max_compression_ratio:
                    raise ArchivePreflightError("Archive compression ratio exceeds the safety limit")

        by_path = {
            _normalise_archive_path(info.filename): info
            for info in infos if not info.is_dir()
        }
        by_basename: dict[str, list[zipfile.ZipInfo]] = defaultdict(list)
        for info in by_path.values():
            by_basename[PurePosixPath(info.filename).name].append(info)

        conversation_infos = sorted(
            (
                info for info in by_path.values()
                if _CONVERSATION_FILE.fullmatch(PurePosixPath(info.filename).name)
            ),
            key=lambda item: item.filename,
        )
        if not conversation_infos:
            raise ArchivePreflightError(
                "No conversations.json or conversations-NNN.json files were found"
            )

        report = ArchivePreflightReport(
            archive_name=path.name,
            archive_size_bytes=path.stat().st_size,
            zip_entry_count=len(infos),
            compressed_entry_bytes=total_compressed,
            uncompressed_entry_bytes=total_uncompressed,
        )

        asset_map: dict[str, str] = {}
        library_records: list[dict[str, Any]] = []
        export_manifest: Any = None
        site_manifest: Any = None
        metadata_paths = (
            ("conversation_asset_file_names.json", "asset_map"),
            ("library_files.json", "library"),
            ("export_manifest.json", "export"),
            ("sites/export_manifest.json", "site"),
        )
        for archive_name, target in metadata_paths:
            info = by_path.get(archive_name)
            if info is None:
                continue
            value = _read_json_entry(archive, info, limits)
            if target == "asset_map":
                if isinstance(value, dict) and all(
                    isinstance(key, str) and isinstance(item, str)
                    for key, item in value.items()
                ):
                    asset_map = value
                else:
                    report.issues.append(
                        PreflightIssue(
                            "invalid_asset_map", "warning",
                            "Asset filename mapping has an unexpected structure.",
                        )
                    )
            elif target == "library":
                if isinstance(value, list):
                    library_records = [
                        item for item in value if isinstance(item, dict)
                    ]
                else:
                    report.issues.append(
                        PreflightIssue(
                            "invalid_library_manifest", "warning",
                            "Library metadata has an unexpected structure.",
                        )
                    )
            elif target == "export":
                export_manifest = value
            else:
                site_manifest = value

        report.asset_mapping_entry_count = len(asset_map)
        report.library_record_count = len(library_records)
        report.export_manifest_file_count = _count_manifest(export_manifest, "export_files")
        report.logical_manifest_file_count = _count_manifest(export_manifest, "logical_files")
        report.site_manifest_artifact_count = _count_manifest(site_manifest, "artifacts")
        report.site_manifest_warning_count = (
            _count_manifest(site_manifest, "inventory_warnings")
            + _count_manifest(site_manifest, "omissions")
            + _count_manifest(site_manifest, "redactions")
            + _count_manifest(site_manifest, "incomplete_corpora")
        )

        conversation_ids: set[str] = set()
        message_ids: set[str] = set()
        message_asset_tokens: set[str] = set()
        for info in conversation_infos:
            counts = _conversation_counts(
                archive, info, limits, conversation_ids, message_ids, message_asset_tokens
            )
            report.conversation_count += counts[0]
            report.message_count += counts[1]
            report.conversations_without_id += counts[2]
            report.duplicate_conversation_ids += counts[3]
            report.messages_without_id += counts[4]
            report.duplicate_message_ids += counts[5]
            report.relationships.message_asset_pointer_values += counts[6]
            report.conversation_files.append(
                ConversationFileSummary(
                    archive_path=info.filename,
                    size_bytes=info.file_size,
                    conversation_count=counts[0],
                    message_count=counts[1],
                )
            )

        report.unique_conversation_ids = len(conversation_ids)
        report.unique_message_ids = len(message_ids)

        dat_infos = [
            info for info in by_path.values()
            if PurePosixPath(info.filename).suffix.lower() == ".dat"
        ]
        report.dat_asset_count = len(dat_infos)
        mapped_keys: dict[str, str] = {}
        for key, original_name in asset_map.items():
            normalised = _normalise_asset_key(key)
            if normalised in mapped_keys:
                report.issues.append(
                    PreflightIssue(
                        "ambiguous_asset_mapping", "warning",
                        "Multiple mapping keys normalise to the same attachment filename.",
                    )
                )
            mapped_keys[normalised] = original_name

        archive_asset_names: set[str] = set()
        for info in dat_infos:
            basename = PurePosixPath(info.filename).name
            if basename in archive_asset_names:
                report.issues.append(
                    PreflightIssue(
                        "duplicate_asset_basename", "warning",
                        "Multiple attachment entries share a basename; references may be ambiguous.",
                    )
                )
            archive_asset_names.add(basename)

        matched_asset_keys = archive_asset_names & set(mapped_keys)
        report.mapped_asset_count = len(matched_asset_keys)
        report.unmapped_asset_count = len(archive_asset_names - set(mapped_keys))

        asset_extensions: Counter[str] = Counter()
        for key in matched_asset_keys:
            extension = PurePosixPath(mapped_keys[key]).suffix.lower() or "[no extension]"
            asset_extensions[extension] += 1
        for info in dat_infos:
            basename = PurePosixPath(info.filename).name
            if basename not in mapped_keys:
                asset_extensions["[unmapped]"] += 1
        report.asset_extension_counts = dict(sorted(asset_extensions.items()))

        library_extensions: Counter[str] = Counter()
        artifact_types: Counter[str] = Counter()
        backing_kinds: Counter[str] = Counter()
        visible_counts: Counter[str] = Counter()
        thread_records = 0
        thread_matches = 0
        message_records = 0
        message_matches = 0
        file_id_matches = 0
        original_name_matches = 0
        mapped_original_names = set(asset_map.values())
        library_file_ids = set()

        for record in library_records:
            extension = record.get("file_extension")
            library_extensions[str(extension).lower() if extension else "[none]"] += 1
            artifact_types[str(record.get("library_artifact_type") or "[none]")] += 1
            backing_kinds[str(record.get("content_backing_kind") or "[none]")] += 1
            visible_counts[str(record.get("is_visible"))] += 1

            thread_id = record.get("origination_thread_id")
            if thread_id:
                thread_records += 1
                if str(thread_id) in conversation_ids:
                    thread_matches += 1
            message_id = record.get("origination_message_id")
            if message_id:
                message_records += 1
                if str(message_id) in message_ids:
                    message_matches += 1

            file_id = record.get("file_id")
            if file_id:
                normalised_id = _normalise_asset_key(str(file_id))
                library_file_ids.add(normalised_id)
                if normalised_id in archive_asset_names:
                    file_id_matches += 1
            file_name = record.get("file_name")
            if isinstance(file_name, str) and file_name in mapped_original_names:
                original_name_matches += 1

        pointer_matches = sum(
            1 for token in message_asset_tokens
            if token in archive_asset_names or token in library_file_ids
        )
        report.library_extension_counts = dict(sorted(library_extensions.items()))
        report.library_artifact_type_counts = dict(sorted(artifact_types.items()))
        report.library_backing_kind_counts = dict(sorted(backing_kinds.items()))
        report.library_visible_counts = dict(sorted(visible_counts.items()))
        report.relationships.library_records = len(library_records)
        report.relationships.records_with_thread_id = thread_records
        report.relationships.thread_ids_matching_conversations = thread_matches
        report.relationships.records_with_message_id = message_records
        report.relationships.message_ids_matching_messages = message_matches
        report.relationships.file_ids_matching_assets = file_id_matches
        report.relationships.original_names_matching_asset_map = original_name_matches
        report.relationships.message_asset_pointers_matching_assets = pointer_matches

        total_asset_bytes = sum(info.file_size for info in dat_infos)
        if hash_assets and total_asset_bytes > limits.max_hash_total_bytes:
            raise ArchivePreflightError(
                "Attachment hashing would exceed the configured total hashing budget"
            )

        hash_groups: dict[str, list[AttachmentSummary]] = defaultdict(list)
        for info in dat_infos:
            basename = PurePosixPath(info.filename).name
            original_name = mapped_keys.get(basename)
            summary = AttachmentSummary(
                archive_path=info.filename,
                original_name=original_name,
                extension=(
                    PurePosixPath(original_name).suffix.lower()
                    if original_name else "[unmapped]"
                ),
                size_bytes=info.file_size,
            )
            if hash_assets:
                digest = hashlib.sha256()
                try:
                    with archive.open(info) as stream:
                        while True:
                            chunk = stream.read(limits.hash_chunk_bytes)
                            if not chunk:
                                break
                            digest.update(chunk)
                except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                    raise ArchivePreflightError(
                        f"Could not safely read attachment entry '{info.filename}'"
                    ) from exc
                digest_value = digest.hexdigest()
                summary.sha256 = digest_value
                hash_groups[digest_value].append(summary)
            report.assets.append(summary)

        if hash_assets:
            report.asset_hashes_computed = True
            report.duplicate_asset_groups = [
                DuplicateAssetGroup(
                    sha256=digest,
                    size_bytes=items[0].size_bytes,
                    archive_paths=[item.archive_path for item in items],
                )
                for digest, items in sorted(hash_groups.items())
                if len(items) > 1
            ]

        if len(conversation_infos) > 1:
            report.issues.append(
                PreflightIssue(
                    "split_conversation_export", "info",
                    "Multiple numbered conversation files were found and inspected together.",
                )
            )
        if report.unmapped_asset_count:
            report.issues.append(
                PreflightIssue(
                    "unmapped_assets", "warning",
                    f"{report.unmapped_asset_count} attachment files have no original-name mapping.",
                )
            )
        if report.duplicate_conversation_ids or report.duplicate_message_ids:
            report.issues.append(
                PreflightIssue(
                    "duplicate_provider_ids", "warning",
                    "Duplicate conversation or message identifiers were found across the archive.",
                )
            )
        if report.site_manifest_warning_count:
            report.issues.append(
                PreflightIssue(
                    "export_manifest_warnings", "warning",
                    "The site export manifest reports warnings, omissions, redactions or incomplete corpora.",
                )
            )

        return report
