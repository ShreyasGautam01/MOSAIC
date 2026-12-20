"""Extract bounded text from supported ChatGPT attachments without unpacking archives."""

from __future__ import annotations

import hashlib
import io
import mimetypes
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from xml.etree import ElementTree

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.importers.preflight import PreflightLimits, scan_chatgpt_archive
from mosaic.repositories import (
    finalize_chatgpt_attachment_extraction,
    get_chatgpt_attachment_extraction_inputs,
    persist_chatgpt_attachment_extraction,
)

EXTRACTOR_NAME = "mosaic_attachment_text"
EXTRACTOR_VERSION = "0.1.0"
DEFAULT_MAX_ASSET_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_TEXT_CHARS = 120_000
DEFAULT_MAX_PDF_PAGES = 300
HASH_CHUNK_BYTES = 8 * 1024 * 1024

_TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".csv", ".json", ".toml", ".xml", ".yaml", ".yml", ".log"
}
_SUPPORTED_EXTENSIONS = _TEXT_EXTENSIONS | {".pdf", ".docx"}
_DOCX_MAX_ENTRIES = 1_000
_DOCX_MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
_DOCX_MAX_DOCUMENT_XML_BYTES = 16 * 1024 * 1024
_XML_DTD_PATTERN = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)


class ChatGPTAttachmentExtractionError(RuntimeError):
    """Attachment text extraction could not be safely completed."""


@dataclass(frozen=True, slots=True)
class AttachmentExtractionResult:
    status: str
    text: str = ""
    error_code: str | None = None
    metadata: dict[str, Any] | None = None
    is_truncated: bool = False


@dataclass(frozen=True, slots=True)
class ChatGPTAttachmentExtractionOutcome:
    source_artifact_id: str
    asset_count: int
    newly_processed: int
    already_processed: int
    reused_content_extractions: int
    bytes_read: int
    distinct_extractions: int
    extracted: int
    truncated: int
    empty: int
    unsupported_type: int
    ambiguous_type: int
    too_large: int
    too_many_pages: int
    encrypted: int
    unsupported_encoding: int
    parser_unavailable: int
    corrupt: int
    failed: int


def _normalise_extension(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text or text in {"[unmapped]", "[no extension]", "unknown", "none"}:
        return None
    if "/" in text:
        guessed = mimetypes.guess_extension(text, strict=False)
        if guessed:
            return guessed.lower()
        return None
    if not text.startswith("."):
        text = f".{text}"
    if not re.fullmatch(r"\.[a-z0-9]{1,12}", text):
        return None
    return text


def _effective_extension(
    asset: dict[str, Any],
    metadata_extensions: list[str],
) -> tuple[str, str | None]:
    candidates: set[str] = set()
    original_name = asset.get("original_name")
    if original_name:
        name_extension = PurePosixPath(
            str(original_name).replace("\\", "/")
        ).suffix.lower()
        normalized_name_extension = _normalise_extension(name_extension)
        if normalized_name_extension:
            candidates.add(normalized_name_extension)
    for value in metadata_extensions:
        normalized = _normalise_extension(value)
        if normalized:
            candidates.add(normalized)
    if len(candidates) > 1:
        return "[ambiguous]", "ambiguous_type"
    if not candidates:
        return "[unknown]", "unsupported_type"
    extension = next(iter(candidates))
    if extension not in _SUPPORTED_EXTENSIONS:
        return extension, "unsupported_type"
    return extension, None


def _truncate(text: str, max_chars: int, metadata: dict[str, Any]) -> AttachmentExtractionResult:
    if len(text) > max_chars:
        return AttachmentExtractionResult(
            status="truncated",
            text=text[:max_chars],
            metadata={**metadata, "original_character_count": len(text)},
            is_truncated=True,
        )
    if not text.strip():
        return AttachmentExtractionResult(status="empty", text="", metadata=metadata)
    return AttachmentExtractionResult(status="extracted", text=text, metadata=metadata)


def _decode_text(data: bytes) -> tuple[str | None, str | None]:
    candidates: list[str] = []
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.append("utf-16")
    elif data.startswith(b"\xef\xbb\xbf"):
        candidates.append("utf-8-sig")
    else:
        candidates.extend(("utf-8", "cp1252", "latin-1"))
    for encoding in candidates:
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return None, None


def _control_character_ratio(text: str) -> float:
    if not text:
        return 0.0
    invalid = sum(
        1 for char in text
        if ord(char) < 32 and char not in "\t\n\r\f"
    )
    return invalid / len(text)


def _extract_plain_text(
    data: bytes,
    *,
    extension: str,
    max_chars: int,
) -> AttachmentExtractionResult:
    text, encoding = _decode_text(data)
    if text is None or _control_character_ratio(text) > 0.01:
        return AttachmentExtractionResult(
            status="unsupported_encoding",
            error_code="text_decode_failed",
        )
    # Keep raw text (including JSON/TOML/CSV formatting); parsing or executing it
    # would be a separate operation with a different trust boundary.
    return _truncate(
        text,
        max_chars,
        {"format": extension, "encoding": encoding},
    )


def _extract_docx(
    data: bytes,
    *,
    max_chars: int,
) -> AttachmentExtractionResult:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as document:
            infos = document.infolist()
            if len(infos) > _DOCX_MAX_ENTRIES:
                return AttachmentExtractionResult(
                    status="too_large", error_code="docx_entry_count_limit"
                )
            if sum(info.file_size for info in infos) > _DOCX_MAX_UNCOMPRESSED_BYTES:
                return AttachmentExtractionResult(
                    status="too_large", error_code="docx_uncompressed_limit"
                )
            document_infos = [
                info for info in infos if info.filename == "word/document.xml"
            ]
            if len(document_infos) != 1:
                return AttachmentExtractionResult(
                    status="corrupt", error_code="docx_document_xml_missing_or_duplicated"
                )
            document_info = document_infos[0]
            if document_info.flag_bits & 0x1:
                return AttachmentExtractionResult(
                    status="encrypted", error_code="docx_member_encrypted"
                )
            if document_info.file_size > _DOCX_MAX_DOCUMENT_XML_BYTES:
                return AttachmentExtractionResult(
                    status="too_large", error_code="docx_document_xml_limit"
                )
            xml_bytes = document.read(document_info)
    except (OSError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return AttachmentExtractionResult(
            status="corrupt", error_code="docx_container_invalid"
        )

    # DOCX XML may be UTF-8 or UTF-16. Removing NUL bytes first makes the
    # declaration guard work for both byte encodings before ElementTree sees it.
    if _XML_DTD_PATTERN.search(xml_bytes.replace(b"\\x00", b"")):
        return AttachmentExtractionResult(
            status="corrupt", error_code="docx_dtd_not_allowed"
        )
    try:
        root = ElementTree.fromstring(xml_bytes)
    except ElementTree.ParseError:
        return AttachmentExtractionResult(
            status="corrupt", error_code="docx_document_xml_invalid"
        )

    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs: list[str] = []
    truncated = False
    character_count = 0
    for paragraph in root.iter(f"{namespace}p"):
        fragments: list[str] = []
        for node in paragraph.iter():
            if node.tag == f"{namespace}t" and node.text:
                fragments.append(node.text)
            elif node.tag == f"{namespace}tab":
                fragments.append("\t")
            elif node.tag in {f"{namespace}br", f"{namespace}cr"}:
                fragments.append("\n")
        paragraph_text = "".join(fragments)
        if not paragraph_text:
            continue
        remaining = max_chars - character_count
        if remaining <= 0:
            truncated = True
            break
        if len(paragraph_text) > remaining:
            paragraphs.append(paragraph_text[:remaining])
            character_count += remaining
            truncated = True
            break
        paragraphs.append(paragraph_text)
        character_count += len(paragraph_text) + 1

    text = "\n".join(paragraphs)
    metadata = {
        "format": ".docx",
        "document_xml_bytes": len(xml_bytes),
        "paragraph_count": len(paragraphs),
    }
    if truncated:
        return AttachmentExtractionResult(
            status="truncated",
            text=text[:max_chars],
            metadata=metadata,
            is_truncated=True,
        )
    return _truncate(text, max_chars, metadata)


def _extract_pdf(
    data: bytes,
    *,
    max_chars: int,
    max_pages: int,
) -> AttachmentExtractionResult:
    try:
        from pypdf import PdfReader
    except ImportError:
        return AttachmentExtractionResult(
            status="parser_unavailable", error_code="pypdf_not_installed"
        )

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                decrypted = reader.decrypt("")
            except Exception:
                decrypted = 0
            if not decrypted:
                return AttachmentExtractionResult(
                    status="encrypted", error_code="pdf_password_required"
                )
        page_count = len(reader.pages)
        if page_count > max_pages:
            return AttachmentExtractionResult(
                status="too_many_pages",
                error_code="pdf_page_limit",
                metadata={"page_count": page_count},
            )

        fragments: list[str] = []
        character_count = 0
        page_errors = 0
        truncated = False
        for page in reader.pages:
            try:
                page_text = page.extract_text() or ""
            except Exception:
                page_errors += 1
                continue
            if not page_text:
                continue
            remaining = max_chars - character_count
            if remaining <= 0:
                truncated = True
                break
            if len(page_text) > remaining:
                fragments.append(page_text[:remaining])
                character_count += remaining
                truncated = True
                break
            fragments.append(page_text)
            character_count += len(page_text) + 1
        text = "\n".join(fragments)
        metadata = {
            "format": ".pdf",
            "page_count": page_count,
            "page_extraction_errors": page_errors,
        }
        if truncated:
            return AttachmentExtractionResult(
                status="truncated",
                text=text[:max_chars],
                metadata=metadata,
                is_truncated=True,
            )
        if page_errors and not text.strip():
            return AttachmentExtractionResult(
                status="failed",
                error_code="pdf_page_text_extraction_failed",
                metadata=metadata,
            )
        return _truncate(text, max_chars, metadata)
    except Exception:
        return AttachmentExtractionResult(
            status="failed", error_code="pdf_parser_failed"
        )


def _extract_payload(
    data: bytes,
    *,
    extension: str,
    max_chars: int,
    max_pdf_pages: int,
) -> AttachmentExtractionResult:
    if extension in _TEXT_EXTENSIONS:
        return _extract_plain_text(data, extension=extension, max_chars=max_chars)
    if extension == ".docx":
        return _extract_docx(data, max_chars=max_chars)
    if extension == ".pdf":
        return _extract_pdf(data, max_chars=max_chars, max_pages=max_pdf_pages)
    return AttachmentExtractionResult(
        status="unsupported_type", error_code="extension_not_allowlisted"
    )


def _safe_source_path(settings: Settings, storage_relpath: str | None) -> Path:
    if not storage_relpath:
        raise ChatGPTAttachmentExtractionError("The source artifact has no managed archive path.")
    try:
        data_root = settings.data_dir.expanduser().resolve(strict=True)
        archive_path = (data_root / storage_relpath).resolve(strict=True)
        archive_path.relative_to(data_root)
    except (OSError, ValueError) as exc:
        raise ChatGPTAttachmentExtractionError(
            "The managed archive path is missing or escapes the MOSAIC data directory."
        ) from exc
    if not archive_path.is_file():
        raise ChatGPTAttachmentExtractionError("The managed source archive is not a regular file.")
    return archive_path


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def extract_chatgpt_attachment_text(
    database: Database,
    settings: Settings,
    *,
    workspace_id: str,
    source_artifact_id: str,
    confirm_extraction: bool,
    max_asset_bytes: int = DEFAULT_MAX_ASSET_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_text_chars: int = DEFAULT_MAX_TEXT_CHARS,
    max_pdf_pages: int = DEFAULT_MAX_PDF_PAGES,
    limits: PreflightLimits | None = None,
) -> ChatGPTAttachmentExtractionOutcome:
    """Extract bounded text from allowlisted attachment formats and store provenance.

    Physical payloads stay inside the source ZIP. Identical content is parsed once
    per effective extension and extractor version, then linked to each physical asset.
    """
    if not confirm_extraction:
        raise ChatGPTAttachmentExtractionError(
            "Explicit confirmation is required; pass --confirm-extraction."
        )
    if min(max_asset_bytes, max_total_bytes, max_text_chars, max_pdf_pages) < 1:
        raise ChatGPTAttachmentExtractionError("All extraction limits must be positive.")
    if max_asset_bytes > 128 * 1024 * 1024:
        raise ChatGPTAttachmentExtractionError("The per-asset byte limit cannot exceed 128 MiB.")
    if max_total_bytes > 2 * 1024 * 1024 * 1024:
        raise ChatGPTAttachmentExtractionError("The total extraction budget cannot exceed 2 GiB.")
    if max_text_chars > 120_000:
        raise ChatGPTAttachmentExtractionError("Extracted text is capped at 120,000 characters per asset.")
    if max_pdf_pages > 1_000:
        raise ChatGPTAttachmentExtractionError("PDF extraction is capped at 1,000 pages per asset.")

    extractor_version = (
        f"{EXTRACTOR_VERSION}-a{max_asset_bytes}-t{max_total_bytes}"
        f"-c{max_text_chars}-p{max_pdf_pages}"
    )
    try:
        inputs = get_chatgpt_attachment_extraction_inputs(
            database,
            workspace_id=workspace_id,
            source_artifact_id=source_artifact_id,
            extractor_name=EXTRACTOR_NAME,
            extractor_version=extractor_version,
        )
    except (LookupError, ValueError, PermissionError) as exc:
        raise ChatGPTAttachmentExtractionError(str(exc)) from exc

    source = inputs["source"]
    archive_path = _safe_source_path(settings, source.get("storage_relpath"))
    expected_sha256 = source.get("sha256")
    if not expected_sha256 or _hash_file(archive_path) != expected_sha256:
        raise ChatGPTAttachmentExtractionError(
            "The retained source archive failed its SHA-256 integrity check; extraction stopped."
        )

    try:
        preflight = scan_chatgpt_archive(archive_path, limits=limits, hash_assets=False)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise ChatGPTAttachmentExtractionError(
            f"The retained source archive failed safety preflight: {exc}"
        ) from exc
    if not preflight.safe_to_continue:
        raise ChatGPTAttachmentExtractionError(
            "The retained source archive contains a blocking preflight issue."
        )

    extensions_by_asset: dict[str, list[str]] = {}
    for row in inputs["metadata_extensions"]:
        value = row.get("file_extension")
        if value:
            extensions_by_asset.setdefault(str(row["asset_id"]), []).append(str(value))

    existing_by_asset = {
        str(row["asset_id"]): row for row in inputs["existing_links"]
    }
    cache_by_identity = {
        (str(row["sha256"]), str(row["effective_extension"])): row
        for row in inputs["cached_extractions"]
    }

    asset_count = len(inputs["assets"])
    newly_processed = 0
    already_processed = 0
    reused_content_extractions = 0
    bytes_read = 0

    try:
        with zipfile.ZipFile(archive_path) as archive:
            entries = {
                PurePosixPath(info.filename).as_posix(): info
                for info in archive.infolist()
                if not info.is_dir()
            }

            for asset in inputs["assets"]:
                asset_id = str(asset["id"])
                extension, type_error = _effective_extension(
                    asset, extensions_by_asset.get(asset_id, [])
                )
                effective_extension = "[ambiguous]" if type_error == "ambiguous_type" else extension
                existing = existing_by_asset.get(asset_id)
                if existing and str(existing["effective_extension"]) == effective_extension:
                    already_processed += 1
                    continue

                result = AttachmentExtractionResult(status="unsupported_type")

                if type_error:
                    result = AttachmentExtractionResult(
                        status=type_error,
                        error_code=(
                            "conflicting_extension_metadata"
                            if type_error == "ambiguous_type"
                            else "extension_unavailable"
                        ),
                    )
                else:
                    cached = cache_by_identity.get((str(asset["sha256"]), extension))
                    if cached:
                        result = AttachmentExtractionResult(
                            status=str(cached["extraction_status"]),
                            error_code="reused_content_extraction",
                        )
                    elif int(asset["byte_size"]) > max_asset_bytes:
                        result = AttachmentExtractionResult(
                            status="too_large", error_code="per_asset_byte_limit"
                        )
                    elif extension not in _SUPPORTED_EXTENSIONS:
                        result = AttachmentExtractionResult(
                            status="unsupported_type", error_code="extension_not_allowlisted"
                        )
                    elif bytes_read + int(asset["byte_size"]) > max_total_bytes:
                        result = AttachmentExtractionResult(
                            status="too_large", error_code="total_byte_budget"
                        )
                    else:
                        info = entries.get(str(asset["archive_path"]))
                        if info is None:
                            result = AttachmentExtractionResult(
                                status="corrupt", error_code="catalog_archive_entry_missing"
                            )
                        elif info.file_size != int(asset["byte_size"]):
                            result = AttachmentExtractionResult(
                                status="corrupt", error_code="catalog_byte_size_mismatch"
                            )
                        else:
                            try:
                                with archive.open(info) as stream:
                                    payload = stream.read(max_asset_bytes + 1)
                                bytes_read += len(payload)
                                if len(payload) > max_asset_bytes:
                                    result = AttachmentExtractionResult(
                                        status="too_large", error_code="per_asset_byte_limit"
                                    )
                                elif hashlib.sha256(payload).hexdigest() != str(asset["sha256"]):
                                    result = AttachmentExtractionResult(
                                        status="corrupt", error_code="asset_sha256_mismatch"
                                    )
                                else:
                                    result = _extract_payload(
                                        payload,
                                        extension=extension,
                                        max_chars=max_text_chars,
                                        max_pdf_pages=max_pdf_pages,
                                    )
                            except (OSError, RuntimeError, zipfile.BadZipFile):
                                result = AttachmentExtractionResult(
                                    status="corrupt", error_code="asset_payload_read_failed"
                                )

                effective_extension = (
                    "[ambiguous]" if result.status == "ambiguous_type" else extension
                )
                text_sha256 = (
                    hashlib.sha256(result.text.encode("utf-8")).hexdigest()
                    if result.text else None
                )
                try:
                    persisted = persist_chatgpt_attachment_extraction(
                        database,
                        workspace_id=workspace_id,
                        source_artifact_id=source_artifact_id,
                        asset_id=asset_id,
                        sha256=str(asset["sha256"]),
                        effective_extension=effective_extension,
                        extractor_name=EXTRACTOR_NAME,
                        extractor_version=extractor_version,
                        extraction_status=result.status,
                        extracted_text=result.text,
                        text_sha256=text_sha256,
                        character_count=len(result.text),
                        is_truncated=result.is_truncated,
                        error_code=result.error_code,
                        metadata={
                            **(result.metadata or {}),
                            "policy": {
                                "max_asset_bytes": max_asset_bytes,
                                "max_total_bytes": max_total_bytes,
                                "max_text_chars": max_text_chars,
                                "max_pdf_pages": max_pdf_pages,
                            },
                        },
                    )
    
                except PermissionError as exc:
                    raise ChatGPTAttachmentExtractionError(str(exc)) from exc
                newly_processed += 1
                if persisted["reused"]:
                    reused_content_extractions += 1
                cache_by_identity[(str(asset["sha256"]), effective_extension)] = {
                    "id": persisted["extraction_id"],
                    "sha256": str(asset["sha256"]),
                    "effective_extension": effective_extension,
                    "extraction_status": result.status,
                }
    except ChatGPTAttachmentExtractionError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ChatGPTAttachmentExtractionError(
            "The retained archive could not be read safely during attachment extraction."
        ) from exc

    try:
        summary = finalize_chatgpt_attachment_extraction(
            database,
            workspace_id=workspace_id,
            source_artifact_id=source_artifact_id,
            extractor_name=EXTRACTOR_NAME,
            extractor_version=extractor_version,
        )
    except (LookupError, ValueError, PermissionError) as exc:
        raise ChatGPTAttachmentExtractionError(str(exc)) from exc

    return ChatGPTAttachmentExtractionOutcome(
        source_artifact_id=source_artifact_id,
        asset_count=asset_count,
        newly_processed=newly_processed,
        already_processed=already_processed,
        reused_content_extractions=reused_content_extractions,
        bytes_read=bytes_read,
        distinct_extractions=summary["distinct_extractions"],
        extracted=summary["extracted"],
        truncated=summary["truncated"],
        empty=summary["empty"],
        unsupported_type=summary["unsupported_type"],
        ambiguous_type=summary["ambiguous_type"],
        too_large=summary["too_large"],
        too_many_pages=summary["too_many_pages"],
        encrypted=summary["encrypted"],
        unsupported_encoding=summary["unsupported_encoding"],
        parser_unavailable=summary["parser_unavailable"],
        corrupt=summary["corrupt"],
        failed=summary["failed"],
    )
