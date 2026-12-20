"""CLI for cataloguing attachments in an already imported ChatGPT archive."""

from __future__ import annotations

import argparse
import sys

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services.chatgpt_attachment_catalog import (
    ChatGPTAttachmentCatalogError,
    catalog_chatgpt_attachments,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mosaic-catalog-chatgpt-attachments",
        description=(
            "Inventory attachment files and export-provided library metadata from a retained "
            "ChatGPT archive. Payloads remain inside the original ZIP and are never extracted."
        ),
    )
    parser.add_argument("source_artifact_id", help="MOSAIC source artifact ID from the import result")
    parser.add_argument(
        "--confirm-catalog",
        action="store_true",
        help="Confirm local hashing and storage of attachment inventory metadata.",
    )
    parser.add_argument(
        "--hash-budget-mib",
        type=int,
        default=2048,
        help="Maximum total attachment bytes to hash (default: 2048 MiB).",
    )
    args = parser.parse_args(argv)

    if args.hash_budget_mib < 1:
        parser.error("--hash-budget-mib must be a positive integer")

    settings = Settings.from_env()
    database = Database(settings.data_dir / "mosaic.sqlite3")
    try:
        database.migrate()
        workspace_id = ensure_default_workspace(database)
        outcome = catalog_chatgpt_attachments(
            database,
            settings,
            workspace_id=workspace_id,
            source_artifact_id=args.source_artifact_id,
            confirm_catalog=args.confirm_catalog,
            hash_budget_bytes=args.hash_budget_mib * 1024 * 1024,
        )
    except ChatGPTAttachmentCatalogError as exc:
        print(f"Attachment cataloguing stopped: {exc}", file=sys.stderr)
        return 2
    except Exception:
        print(
            "Attachment cataloguing failed unexpectedly. The source ZIP is unchanged; "
            "inspect local logs and rerun the same command.",
            file=sys.stderr,
        )
        return 2

    print("\nChatGPT attachment catalog")
    print(f"Source artifact: {outcome.source_artifact_id}")
    print(f"Attachment files: {outcome.asset_count:,}")
    print(f"Mapped attachment names: {outcome.mapped_asset_count:,}")
    print(f"Unmapped attachment names: {outcome.unmapped_asset_count:,}")
    print(f"Attachment payload bytes: {outcome.total_asset_bytes:,}")
    print(f"Library metadata records: {outcome.library_record_count:,}")
    print(f"Metadata linked to assets: {outcome.matched_library_records:,}")
    print(f"Metadata without asset match: {outcome.unmatched_library_records:,}")
    print(f"Ambiguous metadata matches: {outcome.ambiguous_library_records:,}")
    print(f"Exact duplicate-content groups: {outcome.duplicate_content_groups:,}")
    print("Payloads extracted: no")
    print("Message/conversation links: not yet resolved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
