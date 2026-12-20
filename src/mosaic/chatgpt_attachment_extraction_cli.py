"""CLI for bounded extraction of searchable text from ChatGPT attachments."""

from __future__ import annotations

import argparse
import sys

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services.chatgpt_attachment_extraction import (
    ChatGPTAttachmentExtractionError,
    extract_chatgpt_attachment_text,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mosaic-extract-chatgpt-attachments",
        description=(
            "Extract bounded text from allowlisted TXT/Markdown/CSV/JSON/TOML/XML/YAML, "
            "PDF and DOCX attachments. Archives, images, audio and video remain untouched."
        ),
    )
    parser.add_argument("source_artifact_id", help="MOSAIC source artifact ID from the import result")
    parser.add_argument(
        "--confirm-extraction",
        action="store_true",
        help="Confirm local extraction and storage of attachment text.",
    )
    parser.add_argument(
        "--max-asset-mib",
        type=int,
        default=32,
        help="Maximum uncompressed bytes read from one attachment (default: 32 MiB; hard cap: 128 MiB).",
    )
    parser.add_argument(
        "--max-total-mib",
        type=int,
        default=512,
        help="Maximum total attachment bytes read by this run (default: 512 MiB; hard cap: 2 GiB).",
    )
    parser.add_argument(
        "--max-text-chars",
        type=int,
        default=120_000,
        help="Maximum extracted characters per asset (hard cap: 120,000).",
    )
    parser.add_argument(
        "--max-pdf-pages",
        type=int,
        default=300,
        help="Maximum pages extracted from one PDF (hard cap: 1,000).",
    )
    args = parser.parse_args(argv)

    if min(args.max_asset_mib, args.max_total_mib, args.max_text_chars, args.max_pdf_pages) < 1:
        parser.error("All limits must be positive integers")

    settings = Settings.from_env()
    database = Database(settings.data_dir / "mosaic.sqlite3")
    try:
        database.migrate()
        workspace_id = ensure_default_workspace(database)
        outcome = extract_chatgpt_attachment_text(
            database,
            settings,
            workspace_id=workspace_id,
            source_artifact_id=args.source_artifact_id,
            confirm_extraction=args.confirm_extraction,
            max_asset_bytes=args.max_asset_mib * 1024 * 1024,
            max_total_bytes=args.max_total_mib * 1024 * 1024,
            max_text_chars=args.max_text_chars,
            max_pdf_pages=args.max_pdf_pages,
        )
    except ChatGPTAttachmentExtractionError as exc:
        print(f"Attachment text extraction stopped: {exc}", file=sys.stderr)
        return 2
    except Exception:
        print(
            "Attachment text extraction failed unexpectedly. The source ZIP is unchanged; "
            "inspect local logs and rerun the same command.",
            file=sys.stderr,
        )
        return 2

    print("\nChatGPT attachment text extraction")
    print(f"Source artifact: {outcome.source_artifact_id}")
    print(f"Catalogued assets: {outcome.asset_count:,}")
    print(f"New asset results: {outcome.newly_processed:,}")
    print(f"Already processed: {outcome.already_processed:,}")
    print(f"Reused content extractions: {outcome.reused_content_extractions:,}")
    print(f"Distinct extraction records: {outcome.distinct_extractions:,}")
    print(f"Payload bytes read: {outcome.bytes_read:,}")
    print(f"Text extracted: {outcome.extracted:,}")
    print(f"Text truncated: {outcome.truncated:,}")
    print(f"Empty text: {outcome.empty:,}")
    print(f"Unsupported file types: {outcome.unsupported_type:,}")
    print(f"Ambiguous file types: {outcome.ambiguous_type:,}")
    print(f"Over size limit: {outcome.too_large:,}")
    print(f"PDF page limit: {outcome.too_many_pages:,}")
    print(f"Encrypted files: {outcome.encrypted:,}")
    print(f"Unsupported text encoding: {outcome.unsupported_encoding:,}")
    print(f"PDF parser unavailable: {outcome.parser_unavailable:,}")
    print(f"Corrupt files: {outcome.corrupt:,}")
    print(f"Parser failures: {outcome.failed:,}")
    print("Nested archives extracted: no")
    print("Image OCR/audio transcription: no")
    print("Search indexing/embeddings: no")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
