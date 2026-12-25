"""Resumable, batch-transactional ChatGPT archive ingestion."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.importers.chatgpt import parse_chatgpt_json
from mosaic.importers.preflight import (
    ArchivePreflightError,
    PreflightLimits,
    scan_chatgpt_archive,
)
from mosaic.repositories import (
    begin_chatgpt_archive_import_job,
    create_chatgpt_archive_import_job,
    fail_chatgpt_archive_import_job,
    get_chatgpt_archive_import_job,
    persist_chatgpt_archive_batch,
    record_user_permissions,
)


CHATGPT_ARCHIVE_PARSER_VERSION = "0.3.0"


class ChatGPTArchiveImportError(RuntimeError):
    """A ChatGPT archive could not be safely imported or resumed."""


@dataclass(frozen=True, slots=True)
class ChatGPTArchiveImportOutcome:
    source_artifact_id: str
    job_id: str
    conversation_count: int
    message_count: int
    warning_count: int
    duplicate: bool
    resumed: bool


def _copy_and_hash_archive(source: Path, data_dir: Path) -> tuple[str, str, int]:
    """Hash the selected archive, then copy it only when managed storage lacks it."""
    source = source.expanduser().resolve()
    if not source.is_file():
        raise ChatGPTArchiveImportError("The selected archive path is not a readable file")
    if source.suffix.lower() != ".zip":
        raise ChatGPTArchiveImportError("ChatGPT archive import requires a .zip file")

    size = source.stat().st_size
    if size <= 0:
        raise ChatGPTArchiveImportError("The selected archive is empty")

    digest = hashlib.sha256()
    with source.open("rb") as stream:
        while True:
            chunk = stream.read(8 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    sha256 = digest.hexdigest()

    data_dir.mkdir(parents=True, exist_ok=True)
    relative = Path("sources") / sha256[:2] / f"{sha256}.zip"
    target = data_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if target.stat().st_size != size:
            raise ChatGPTArchiveImportError(
                "A content-addressed source file exists with an unexpected size."
            )
        stored_digest = hashlib.sha256()
        with target.open("rb") as stored_stream:
            while True:
                chunk = stored_stream.read(8 * 1024 * 1024)
                if not chunk:
                    break
                stored_digest.update(chunk)
        if stored_digest.hexdigest() != sha256:
            raise ChatGPTArchiveImportError(
                "The existing content-addressed source file failed its SHA-256 integrity check."
            )
        return sha256, relative.as_posix(), size

    free_bytes = shutil.disk_usage(data_dir).free
    if free_bytes < size + 32 * 1024 * 1024:
        raise ChatGPTArchiveImportError(
            "Insufficient free space in MOSAIC data storage. Set MOSAIC_DATA_DIR "
            "to a drive with enough free space and retry."
        )

    staging_dir = data_dir / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix="chatgpt-", suffix=".tmp", dir=staging_dir)
    temporary = Path(temp_name)
    copied_digest = hashlib.sha256()
    copied = 0
    try:
        with os.fdopen(descriptor, "wb") as destination, source.open("rb") as stream:
            while True:
                chunk = stream.read(8 * 1024 * 1024)
                if not chunk:
                    break
                destination.write(chunk)
                copied_digest.update(chunk)
                copied += len(chunk)
            destination.flush()
            os.fsync(destination.fileno())
        if copied != size or copied_digest.hexdigest() != sha256:
            raise ChatGPTArchiveImportError(
                "The source archive changed while it was being copied; retry with a stable file."
            )
        os.replace(temporary, target)
        return sha256, relative.as_posix(), size
    finally:
        temporary.unlink(missing_ok=True)

def execute_chatgpt_archive_import(
    database: Database,
    settings: Settings,
    *,
    workspace_id: str,
    archive_path: str | Path,
    confirm_local_storage: bool,
    enable_local_indexing: bool = False,
    enable_semantic_analysis: bool = False,
    enable_strategy_analysis: bool = False,
    enable_cross_provider_transfer: bool = False,
    progress_callback: Callable[[str, int, int], None] | None = None,
    limits: PreflightLimits | None = None,
) -> ChatGPTArchiveImportOutcome:
    """Import a ChatGPT archive one numbered JSON file per SQLite transaction.

    The original ZIP is retained in the MOSAIC content-addressed source store.
    Re-running the same command resumes from the last committed JSON entry.
    Attachments remain inside the original ZIP in this slice; cataloguing and
    linking their contents are implemented in a later milestone.
    """
    if not confirm_local_storage:
        raise ChatGPTArchiveImportError(
            "Explicit local-storage confirmation is required; pass --confirm-local-storage."
        )
    source = Path(archive_path).expanduser()
    try:
        report = scan_chatgpt_archive(source, limits=limits, hash_assets=False)
    except ArchivePreflightError as exc:
        raise ChatGPTArchiveImportError(f"Archive preflight rejected the file: {exc}") from exc
    if not report.safe_to_continue:
        raise ChatGPTArchiveImportError("Archive preflight reported a blocking safety error.")
    if report.conversations_without_id:
        raise ChatGPTArchiveImportError(
            "Some conversations have no provider ID; this importer currently requires stable conversation IDs."
        )

    sha256, storage_relpath, byte_size = _copy_and_hash_archive(source, settings.data_dir)
    managed_archive = settings.data_dir / storage_relpath
    try:
        stored_report = scan_chatgpt_archive(managed_archive, limits=limits, hash_assets=False)
    except ArchivePreflightError as exc:
        raise ChatGPTArchiveImportError(
            "The managed source copy failed archive preflight validation."
        ) from exc
    if (
        stored_report.conversation_files != report.conversation_files
        or stored_report.conversation_count != report.conversation_count
        or stored_report.message_count != report.message_count
    ):
        raise ChatGPTArchiveImportError(
            "The archive changed between preflight and managed storage; no conversation batch was imported."
        )
    report = stored_report
    record_user_permissions(
        database,
        workspace_id,
        "chatgpt",
        allow_store=True,
        allow_index=enable_local_indexing,
        allow_derive=enable_semantic_analysis,
        allow_strategy_analysis=enable_semantic_analysis and enable_strategy_analysis,
        allow_cross_provider_transfer=enable_cross_provider_transfer,
    )
    entry_paths = [item.archive_path for item in report.conversation_files]
    artifact_id, job_id, already_complete = create_chatgpt_archive_import_job(
        database,
        workspace_id=workspace_id,
        filename=source.name,
        storage_relpath=storage_relpath,
        sha256=sha256,
        byte_size=byte_size,
        entry_paths=entry_paths,
        parser_version=CHATGPT_ARCHIVE_PARSER_VERSION,
    )
    if already_complete:
        state = get_chatgpt_archive_import_job(
            database, workspace_id=workspace_id, job_id=job_id
        )
        payload = state["payload"] if state else {}
        return ChatGPTArchiveImportOutcome(
            source_artifact_id=artifact_id,
            job_id=job_id,
            conversation_count=int(payload.get("conversation_count", 0)),
            message_count=int(payload.get("message_count", 0)),
            warning_count=len(payload.get("warnings", [])),
            duplicate=True,
            resumed=False,
        )

    job = get_chatgpt_archive_import_job(database, workspace_id=workspace_id, job_id=job_id)
    if not job:
        raise ChatGPTArchiveImportError("The import job could not be loaded.")
    payload = job["payload"]
    next_index = int(payload.get("next_entry_index", 0))
    resumed = next_index > 0 or job["status"] in {"running", "failed"}
    begin_chatgpt_archive_import_job(
        database, workspace_id=workspace_id, job_id=job_id
    )

    managed_archive = settings.data_dir / storage_relpath
    try:
        with zipfile.ZipFile(managed_archive) as archive:
            infos = {info.filename: info for info in archive.infolist() if not info.is_dir()}
            for entry_index in range(next_index, len(entry_paths)):
                entry_path = entry_paths[entry_index]
                info = infos.get(entry_path)
                if info is None:
                    raise ChatGPTArchiveImportError(
                        f"Conversation entry disappeared from the stored archive: {entry_path}"
                    )
                active_limits = limits or PreflightLimits()
                if info.file_size > active_limits.max_metadata_json_bytes:
                    raise ChatGPTArchiveImportError(
                        f"Conversation JSON entry exceeds the configured inspection limit: {entry_path}"
                    )
                with archive.open(info) as stream:
                    content = stream.read(active_limits.max_metadata_json_bytes + 1)
                if len(content) > active_limits.max_metadata_json_bytes:
                    raise ChatGPTArchiveImportError(
                        f"Conversation JSON entry exceeds the configured inspection limit: {entry_path}"
                    )
                conversations, parser_warnings = parse_chatgpt_json(content)
                committed = persist_chatgpt_archive_batch(
                    database,
                    workspace_id=workspace_id,
                    artifact_id=artifact_id,
                    job_id=job_id,
                    expected_entry_index=entry_index,
                    entry_count=len(entry_paths),
                    entry_path=entry_path,
                    conversations=conversations,
                    parser_warnings=parser_warnings,
                )
                state = get_chatgpt_archive_import_job(
                    database, workspace_id=workspace_id, job_id=job_id
                )
                if state is None:
                    raise ChatGPTArchiveImportError("Import job disappeared during processing.")
                current_payload = state["payload"]
                current_index = int(current_payload.get("next_entry_index", 0))
                if progress_callback and committed:
                    progress_callback(entry_path, current_index, len(entry_paths))
                if current_index > entry_index + 1:
                    # Another local worker advanced the cursor; continue from its committed point.
                    break
    except Exception as exc:
        fail_chatgpt_archive_import_job(
            database,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
            job_id=job_id,
            error_code=type(exc).__name__,
            safe_message="Archive import stopped. Rerun the same command to resume from the last committed file.",
        )
        if isinstance(exc, ChatGPTArchiveImportError):
            raise
        raise ChatGPTArchiveImportError(
            "Archive import stopped. Rerun the same command to resume from the last committed file."
        ) from exc

    final_state = get_chatgpt_archive_import_job(
        database, workspace_id=workspace_id, job_id=job_id
    )
    if final_state is None:
        raise ChatGPTArchiveImportError("Import job state could not be retrieved.")
    final_payload = final_state["payload"]
    if final_state["status"] != "completed":
        raise ChatGPTArchiveImportError(
            "Archive import did not finish. Rerun the same command to resume."
        )
    return ChatGPTArchiveImportOutcome(
        source_artifact_id=artifact_id,
        job_id=job_id,
        conversation_count=int(final_payload.get("conversation_count", 0)),
        message_count=int(final_payload.get("message_count", 0)),
        warning_count=len(final_payload.get("warnings", [])),
        duplicate=False,
        resumed=resumed,
    )
