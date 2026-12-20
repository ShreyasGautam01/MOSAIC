"""CLI for resumable local ChatGPT archive ingestion."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services.chatgpt_archive_import import (
    ChatGPTArchiveImportError,
    execute_chatgpt_archive_import,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mosaic-import-chatgpt",
        description=(
            "Import a ChatGPT export locally in resumable JSON-file batches. "
            "Attachments remain preserved inside the original archive in this release."
        ),
    )
    parser.add_argument("archive", type=Path, help="Path to the ChatGPT export ZIP")
    parser.add_argument(
        "--confirm-local-storage",
        action="store_true",
        help="Confirm that MOSAIC may retain a managed local copy of the selected archive.",
    )
    parser.add_argument(
        "--allow-indexing",
        action="store_true",
        help="Enable local FTS indexing for imported ChatGPT messages.",
    )
    parser.add_argument(
        "--allow-semantic-analysis",
        action="store_true",
        help="Permit later local or user-mediated semantic analysis of this source.",
    )
    parser.add_argument(
        "--allow-strategy-analysis",
        action="store_true",
        help="Permit analysis of externally observable conversation strategies.",
    )
    parser.add_argument(
        "--allow-cross-provider-transfer",
        action="store_true",
        help="Permit selected user-approved source material to be used in cross-provider handoffs.",
    )
    args = parser.parse_args(argv)

    if args.allow_strategy_analysis and not args.allow_semantic_analysis:
        parser.error("--allow-strategy-analysis requires --allow-semantic-analysis")
    if not args.confirm_local_storage:
        parser.error(
            "Local storage is opt-in. Review the archive and pass --confirm-local-storage to proceed."
        )

    settings = Settings.from_env()
    database = Database(settings.data_dir / "mosaic.sqlite3")
    try:
        database.migrate()
        workspace_id = ensure_default_workspace(database)

        def report_progress(entry: str, completed: int, total: int) -> None:
            print(f"[{completed}/{total}] Committed {entry}", flush=True)

        outcome = execute_chatgpt_archive_import(
            database,
            settings,
            workspace_id=workspace_id,
            archive_path=args.archive,
            confirm_local_storage=args.confirm_local_storage,
            enable_local_indexing=args.allow_indexing,
            enable_semantic_analysis=args.allow_semantic_analysis,
            enable_strategy_analysis=args.allow_strategy_analysis,
            enable_cross_provider_transfer=args.allow_cross_provider_transfer,
            progress_callback=report_progress,
        )
    except ChatGPTArchiveImportError as exc:
        print(f"Import stopped: {exc}", file=sys.stderr)
        print(
            "The original archive is unchanged. Rerun the same command after resolving "
            "the issue; completed JSON batches are retained and will not be inserted twice.",
            file=sys.stderr,
        )
        return 2
    except Exception:
        print(
            "Import failed unexpectedly. Inspect the local application logs and rerun "
            "the same command to resume from the last committed batch.",
            file=sys.stderr,
        )
        return 2

    print("\nChatGPT archive import result")
    print(f"Source artifact: {outcome.source_artifact_id}")
    print(f"Import job: {outcome.job_id}")
    print(f"Conversations imported: {outcome.conversation_count:,}")
    print(f"Messages imported: {outcome.message_count:,}")
    print(f"Parser warnings: {outcome.warning_count:,}")
    print(f"Resumed previous import: {'yes' if outcome.resumed else 'no'}")
    print(f"Already imported source: {'yes' if outcome.duplicate else 'no'}")
    print("Attachments: preserved inside the original ZIP; cataloguing is a later slice.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
