"""Foreground CLI for resumable semantic analysis of one imported source artifact."""

from __future__ import annotations

import argparse
import asyncio
import sys

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services.semantic_archive import (
    SemanticArchiveAnalysisError,
    execute_semantic_archive_analysis,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mosaic-analyse-chatgpt",
        description=(
            "Run bounded local semantic analysis over a permitted source artifact. "
            "The command checkpoints after each episode and can be rerun to resume."
        ),
    )
    parser.add_argument("source_artifact_id", help="Imported source artifact ID")
    parser.add_argument(
        "--confirm-semantic-analysis",
        action="store_true",
        help="Confirm that MOSAIC may derive and store semantic candidates from this source.",
    )
    parser.add_argument(
        "--max-episodes",
        type=int,
        default=None,
        help="Stop after this many additional episodes and leave the job resumable.",
    )
    parser.add_argument(
        "--new-job",
        action="store_true",
        help="Create a new analysis run instead of resuming the most recent matching job.",
    )
    args = parser.parse_args(argv)
    if not args.confirm_semantic_analysis:
        parser.error(
            "Semantic analysis is opt-in. Review the source permissions and pass --confirm-semantic-analysis."
        )
    if args.max_episodes is not None and args.max_episodes < 1:
        parser.error("--max-episodes must be a positive integer")

    settings = Settings.from_env()
    database = Database(settings.data_dir / "mosaic.sqlite3")
    try:
        database.migrate()
        workspace_id = ensure_default_workspace(database)

        def report_progress(title: str, episode_no: int, completed: int, total: int) -> None:
            print(
                f"[{completed}/{total}] Completed episode {episode_no}: {title[:100]}",
                flush=True,
            )

        outcome = asyncio.run(
            execute_semantic_archive_analysis(
                database,
                settings,
                workspace_id=workspace_id,
                source_artifact_id=args.source_artifact_id,
                confirm_semantic_analysis=args.confirm_semantic_analysis,
                max_episodes=args.max_episodes,
                new_job=args.new_job,
                progress_callback=report_progress,
            )
        )
    except KeyboardInterrupt:
        print(
            "\nSemantic analysis cancelled. The last committed episode is checkpointed; "
            "rerun the same command to resume.",
            file=sys.stderr,
        )
        return 130
    except (SemanticArchiveAnalysisError, PermissionError, LookupError, ValueError, RuntimeError) as exc:
        print(f"Semantic analysis stopped: {exc}", file=sys.stderr)
        print(
            "Completed episodes remain persisted. Rerun the same command to resume, "
            "or pass --new-job after reviewing source or pipeline changes.",
            file=sys.stderr,
        )
        return 2

    print("\nSemantic archive analysis result")
    print(f"Source artifact: {outcome.source_artifact_id}")
    print(f"Processing job: {outcome.job_id}")
    print(f"Status: {outcome.status}")
    print(f"Completed episodes: {outcome.completed_episodes:,}/{outcome.total_episodes:,}")
    print(f"New semantic runs: {outcome.new_runs:,}")
    print(f"Replayed runs: {outcome.replayed_runs:,}")
    print(f"Progress: {outcome.progress:.1%}")
    print(f"Resumed previous job: {'yes' if outcome.resumed else 'no'}")
    if outcome.status != "completed":
        print("Run the same command again to resume from the next uncommitted episode.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
