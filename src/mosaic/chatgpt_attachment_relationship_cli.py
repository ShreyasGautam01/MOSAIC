"""CLI for resolving attachment references in a retained ChatGPT archive."""

from __future__ import annotations

import argparse
import sys

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services.chatgpt_attachment_relationships import (
    ChatGPTAttachmentRelationshipError,
    resolve_chatgpt_attachment_relationships,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mosaic-link-chatgpt-attachments",
        description=(
            "Resolve attachment file pointers and library-origin IDs to imported messages. "
            "Ambiguous and missing links are retained as unresolved evidence."
        ),
    )
    parser.add_argument("source_artifact_id", help="MOSAIC source artifact ID from the import result")
    parser.add_argument(
        "--confirm-linking",
        action="store_true",
        help="Confirm local resolution and storage of attachment relationship evidence.",
    )
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    database = Database(settings.data_dir / "mosaic.sqlite3")
    try:
        database.migrate()
        workspace_id = ensure_default_workspace(database)
        outcome = resolve_chatgpt_attachment_relationships(
            database,
            settings,
            workspace_id=workspace_id,
            source_artifact_id=args.source_artifact_id,
            confirm_linking=args.confirm_linking,
        )
    except ChatGPTAttachmentRelationshipError as exc:
        print(f"Attachment relationship resolution stopped: {exc}", file=sys.stderr)
        return 2
    except Exception:
        print(
            "Attachment relationship resolution failed unexpectedly. The source ZIP is unchanged; "
            "inspect local logs and rerun the same command.",
            file=sys.stderr,
        )
        return 2

    print("\nChatGPT attachment relationship result")
    print(f"Source artifact: {outcome.source_artifact_id}")
    print(f"Total reference records: {outcome.total_references:,}")
    print(f"Message pointer references: {outcome.message_pointer_references:,}")
    print(f"Library-origin references: {outcome.library_origin_references:,}")
    print(f"Assets resolved: {outcome.assets_resolved:,}")
    print(f"Assets not found: {outcome.assets_not_found:,}")
    print(f"Assets ambiguous: {outcome.assets_ambiguous:,}")
    print(f"Messages resolved: {outcome.messages_resolved:,}")
    print(f"Conversation-only links: {outcome.conversations_only:,}")
    print(f"Conversations not found: {outcome.conversations_not_found:,}")
    print(f"Conversations ambiguous: {outcome.conversations_ambiguous:,}")
    print(f"Messages not found: {outcome.messages_not_found:,}")
    print(f"Messages ambiguous: {outcome.messages_ambiguous:,}")
    print("Attachment payloads extracted: no")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
