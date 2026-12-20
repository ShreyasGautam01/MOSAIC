"""Inventory ChatGPT archive attachments without extracting their payloads."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.importers.preflight import PreflightLimits, scan_chatgpt_archive
from mosaic.repositories import (
    get_chatgpt_archive_source,
    persist_chatgpt_attachment_catalog,
)

CATALOG_VERSION = "0.1.0"
DEFAULT_HASH_BUDGET_BYTES = 2 * 1024 * 1024 * 1024
HASH_CHUNK_BYTES = 8 * 1024 * 1024

_LIBRARY_METADATA_KEYS = {
    "file_id",
    "file_name",
    "file_extension",
    "origination_thread_id",
    "origination_message_id",
    "library_artifact_type",
    "content_backing_kind",
    "is_visible",
    "created_at",
    "updated_at",
    "mime_type",
    "source",
}


class ChatGPTAttachmentCatalogError(RuntimeError):
    """The retained archive cannot be safely inventoried."""


@dataclass(frozen=True, slots=True)
class ChatGPTAttachmentCatalogOutcome:
    source_artifact_id: str
    asset_count: int
    mapped_asset_count: int
    unmapped_asset_count: int
    total_asset_bytes: int
    library_record_count: int
    matched_library_records: int
    unmatched_library_records: int
    ambiguous_library_records: int
    duplicate_content_groups: int


def _normalise_asset_key(value: str) -> str:
    key = PurePosixPath(value.replace("\\", "/")).name
    if key.startswith(("file-", "file_")) and not key.lower().endswith(".dat"):
        key += ".dat"
    return key


def _hash_stream(stream: BinaryIO) -> str:
    digest = hashlib.sha256()
    while True:
        chunk = stream.read(HASH_CHUNK_BYTES)
        if not chunk:
            break
        digest.update(chunk)
    return digest.hexdigest()


def _read_archive_json(
    archive: zipfile.ZipFile,
    entries: dict[str, zipfile.ZipInfo],
    name: str,
    *,
    max_bytes: int,
) -> Any | None:
    info = entries.get(name)
    if info is None:
        return None
    if info.file_size > max_bytes:
        raise ChatGPTAttachmentCatalogError(
            f"Archive metadata entry '{name}' exceeds the inspection limit."
        )
    try:
        with archive.open(info) as raw:
            with io.TextIOWrapper(raw, encoding="utf-8-sig") as stream:
                return json.load(stream)
    except (UnicodeDecodeError, json.JSONDecodeError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ChatGPTAttachmentCatalogError(
            f"Archive metadata entry '{name}' could not be read as valid JSON."
        ) from exc


def _safe_source_path(settings: Settings, storage_relpath: str | None) -> Path:
    if not storage_relpath:
        raise ChatGPTAttachmentCatalogError("The source artifact has no managed archive path.")
    try:
        data_root = settings.data_dir.expanduser().resolve(strict=True)
        archive_path = (data_root / storage_relpath).resolve(strict=True)
        archive_path.relative_to(data_root)
    except (OSError, ValueError) as exc:
        raise ChatGPTAttachmentCatalogError(
            "The managed archive path is missing or escapes the MOSAIC data directory."
        ) from exc
    if not archive_path.is_file():
        raise ChatGPTAttachmentCatalogError("The managed source archive is not a regular file.")
    return archive_path


def _verify_source_hash(path: Path, expected_sha256: str | None) -> None:
    if not expected_sha256 or len(expected_sha256) != 64:
        raise ChatGPTAttachmentCatalogError("The source artifact has no valid SHA-256 identity.")
    try:
        with path.open("rb") as stream:
            actual = _hash_stream(stream)
    except OSError as exc:
        raise ChatGPTAttachmentCatalogError("The managed source archive could not be read.") from exc
    if actual != expected_sha256:
        raise ChatGPTAttachmentCatalogError(
            "The retained source archive failed its SHA-256 integrity check; cataloguing stopped."
        )


def _optional_text(record: dict[str, Any], key: str) -> str | None:
    value = record.get(key)
    if value is None or value == "":
        return None
    return str(value)[:2_000]


def _visible_value(record: dict[str, Any]) -> int | None:
    value = record.get("is_visible")
    if isinstance(value, bool):
        return int(value)
    if value in (0, 1):
        return int(value)
    return None


def _match_library_record(
    record: dict[str, Any],
    assets_by_key: dict[str, list[dict[str, Any]]],
    assets_by_name: dict[str, list[dict[str, Any]]],
) -> tuple[str, str | None]:
    file_id = _optional_text(record, "file_id")
    file_name = _optional_text(record, "file_name")

    candidates: list[dict[str, Any]] = []
    if file_id:
        candidates = assets_by_key.get(_normalise_asset_key(file_id), [])
    if len(candidates) == 1:
        return "matched", str(candidates[0]["archive_path"])
    if len(candidates) > 1:
        return "ambiguous", None

    if file_name:
        candidates = assets_by_name.get(file_name, [])
    if len(candidates) == 1:
        return "matched", str(candidates[0]["archive_path"])
    if len(candidates) > 1:
        return "ambiguous", None
    return "unmatched", None


def catalog_chatgpt_attachments(
    database: Database,
    settings: Settings,
    *,
    workspace_id: str,
    source_artifact_id: str,
    confirm_catalog: bool,
    hash_budget_bytes: int = DEFAULT_HASH_BUDGET_BYTES,
    limits: PreflightLimits | None = None,
) -> ChatGPTAttachmentCatalogOutcome:
    """Hash and catalogue .dat entries and library metadata in a retained source ZIP.

    The ZIP is never extracted or modified. Payload bytes remain archive-backed;
    this operation stores checksums, names, sizes and export-supplied metadata only.
    """
    if not confirm_catalog:
        raise ChatGPTAttachmentCatalogError(
            "Explicit confirmation is required; pass --confirm-catalog."
        )
    if hash_budget_bytes < 1:
        raise ChatGPTAttachmentCatalogError("The attachment hash budget must be positive.")

    source = get_chatgpt_archive_source(
        database, workspace_id=workspace_id, source_artifact_id=source_artifact_id
    )
    if source is None:
        raise ChatGPTAttachmentCatalogError(
            "The requested source artifact was not found in the selected workspace."
        )
    if source["provider"] != "chatgpt" or source["source_type"] != "archive":
        raise ChatGPTAttachmentCatalogError("Only imported ChatGPT archive sources are supported.")
    if source["parse_status"] not in {"complete", "partial"}:
        raise ChatGPTAttachmentCatalogError(
            "The source conversation import must complete before attachments are catalogued."
        )

    archive_path = _safe_source_path(settings, source.get("storage_relpath"))
    _verify_source_hash(archive_path, source.get("sha256"))

    try:
        preflight = scan_chatgpt_archive(archive_path, limits=limits, hash_assets=False)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise ChatGPTAttachmentCatalogError(
            f"The retained source archive failed safety preflight: {exc}"
        ) from exc
    if not preflight.safe_to_continue:
        raise ChatGPTAttachmentCatalogError(
            "The retained source archive contains a blocking preflight issue."
        )

    active_limits = limits or PreflightLimits()
    try:
        with zipfile.ZipFile(archive_path) as archive:
            entries = {
                PurePosixPath(info.filename).as_posix(): info
                for info in archive.infolist()
                if not info.is_dir()
            }
            asset_map_value = _read_archive_json(
                archive, entries, "conversation_asset_file_names.json",
                max_bytes=active_limits.max_metadata_json_bytes,
            )
            library_value = _read_archive_json(
                archive, entries, "library_files.json",
                max_bytes=active_limits.max_metadata_json_bytes,
            )

            asset_map: dict[str, list[str]] = {}
            if isinstance(asset_map_value, dict):
                for key, value in asset_map_value.items():
                    if isinstance(key, str) and isinstance(value, str):
                        asset_map.setdefault(_normalise_asset_key(key), []).append(value)

            if library_value is None:
                library_records_raw: list[dict[str, Any]] = []
            elif isinstance(library_value, list):
                library_records_raw = [
                    item for item in library_value if isinstance(item, dict)
                ]
            else:
                raise ChatGPTAttachmentCatalogError(
                    "library_files.json has an unexpected structure; no catalogue rows were written."
                )

            dat_infos = [
                info for info in entries.values()
                if PurePosixPath(info.filename).suffix.lower() == ".dat"
            ]
            total_asset_bytes = sum(info.file_size for info in dat_infos)
            if total_asset_bytes > hash_budget_bytes:
                raise ChatGPTAttachmentCatalogError(
                    "Hashing all attachment payloads would exceed the configured budget. "
                    "Increase --hash-budget-mib only after reviewing the archive size."
                )

            assets: list[dict[str, Any]] = []
            assets_by_key: dict[str, list[dict[str, Any]]] = {}
            assets_by_name: dict[str, list[dict[str, Any]]] = {}
            for info in dat_infos:
                archive_path_name = PurePosixPath(info.filename).as_posix()
                asset_key = PurePosixPath(info.filename).name
                mapped_names = asset_map.get(asset_key, [])
                original_name = mapped_names[0] if len(mapped_names) == 1 else None
                extension = (
                    PurePosixPath(original_name).suffix.lower()
                    if original_name else "[unmapped]"
                )
                try:
                    with archive.open(info) as stream:
                        sha256 = _hash_stream(stream)
                except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                    raise ChatGPTAttachmentCatalogError(
                        f"Attachment entry '{archive_path_name}' could not be read safely."
                    ) from exc
                asset = {
                    "archive_path": archive_path_name,
                    "asset_key": asset_key,
                    "original_name": original_name,
                    "extension": extension or "[no extension]",
                    "byte_size": info.file_size,
                    "sha256": sha256,
                    "zip_crc32": info.CRC,
                }
                assets.append(asset)
                assets_by_key.setdefault(asset_key, []).append(asset)
                if original_name:
                    assets_by_name.setdefault(original_name, []).append(asset)

            metadata_rows: list[dict[str, Any]] = []
            for index, record in enumerate(library_records_raw):
                match_status, asset_archive_path = _match_library_record(
                    record, assets_by_key, assets_by_name
                )
                metadata_rows.append({
                    "record_index": index,
                    "asset_archive_path": asset_archive_path,
                    "provider_file_id": _optional_text(record, "file_id"),
                    "file_name": _optional_text(record, "file_name"),
                    "file_extension": _optional_text(record, "file_extension"),
                    "origination_thread_id": _optional_text(record, "origination_thread_id"),
                    "origination_message_id": _optional_text(record, "origination_message_id"),
                    "library_artifact_type": _optional_text(record, "library_artifact_type"),
                    "content_backing_kind": _optional_text(record, "content_backing_kind"),
                    "is_visible": _visible_value(record),
                    "asset_match_status": match_status,
                    "metadata": {
                        key: record[key]
                        for key in _LIBRARY_METADATA_KEYS
                        if key in record
                    },
                })
    except ChatGPTAttachmentCatalogError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ChatGPTAttachmentCatalogError(
            "The retained source archive could not be inventoried safely."
        ) from exc

    counts = persist_chatgpt_attachment_catalog(
        database,
        workspace_id=workspace_id,
        source_artifact_id=source_artifact_id,
        assets=assets,
        library_records=metadata_rows,
        catalog_version=CATALOG_VERSION,
    )
    mapped_asset_count = sum(asset["original_name"] is not None for asset in assets)
    return ChatGPTAttachmentCatalogOutcome(
        source_artifact_id=source_artifact_id,
        asset_count=counts["asset_count"],
        mapped_asset_count=mapped_asset_count,
        unmapped_asset_count=len(assets) - mapped_asset_count,
        total_asset_bytes=total_asset_bytes,
        library_record_count=counts["library_record_count"],
        matched_library_records=counts["matched_library_records"],
        unmatched_library_records=counts["unmatched_library_records"],
        ambiguous_library_records=counts["ambiguous_library_records"],
        duplicate_content_groups=counts["duplicate_content_groups"],
    )
