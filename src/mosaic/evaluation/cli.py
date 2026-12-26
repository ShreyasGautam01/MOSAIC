"""Local CLI for preparing, validating and running semantic evaluation pilots."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.evaluation.annotations import (
    EvaluationDatasetLoadError,
    load_dataset_manifest,
    load_json_document,
)
from mosaic.evaluation.contracts import CaseAdjudication
from mosaic.evaluation.integration import evaluate_saved_dataset
from mosaic.evaluation.preparation import (
    load_evaluation_selection,
    prepare_evaluation_dataset,
)
from mosaic.repositories import get_conversation, get_policy_flags
from mosaic.semantic.segmentation import segment_messages


def _database_path(value: Path | None) -> Path:
    path = value if value is not None else Settings.from_env().data_dir / "mosaic.sqlite3"
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise ValueError(
            "MOSAIC database file is unavailable. Pass --database or configure MOSAIC_DATA_DIR."
        )
    return resolved


def _private_evaluation_root(database: Database) -> Path:
    return database.path.parent / "evaluation" / "semantic"


def _validate_output_path(
    requested: Path,
    *,
    database: Database,
    reports: bool,
) -> Path:
    root = _private_evaluation_root(database)
    if reports:
        root = root / "reports"
    output = requested.expanduser().resolve()
    try:
        output.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(
            "Evaluation outputs must stay under the ignored local data/evaluation/semantic directory"
        ) from exc
    if output.suffix.lower() != ".json":
        raise ValueError("Evaluation output files must use the .json extension")
    if output.exists():
        raise FileExistsError("Evaluation output already exists; choose a new filename")
    return output


def _write_private_json(output: Path, content: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.tmp")
    if temporary.exists():
        raise FileExistsError("A previous temporary evaluation output exists; inspect it before retrying")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.write("\n")
        temporary.replace(output)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_run_mapping(path: Path) -> dict[str, str]:
    payload = load_json_document(path)
    if not isinstance(payload, dict) or not payload:
        raise EvaluationDatasetLoadError("Semantic run mapping must be a non-empty JSON object")
    if any(
        not isinstance(case_id, str)
        or not case_id.strip()
        or not isinstance(run_id, str)
        or not run_id.strip()
        for case_id, run_id in payload.items()
    ):
        raise EvaluationDatasetLoadError(
            "Semantic run mapping keys and values must be non-empty strings"
        )
    return dict(payload)


def _load_adjudications(path: Path) -> list[CaseAdjudication]:
    payload = load_json_document(path)
    if not isinstance(payload, list):
        raise EvaluationDatasetLoadError("Adjudications must be a JSON array")
    try:
        return [CaseAdjudication.model_validate(item) for item in payload]
    except ValidationError as exc:
        issues = [
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors(include_input=False)
        ]
        raise EvaluationDatasetLoadError(
            "Adjudication file failed validation: " + "; ".join(issues[:10])
        ) from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mosaic-eval-semantic",
        description=(
            "Prepare and run offline semantic evaluations against human-reviewed "
            "episode annotations and explicitly selected saved semantic runs."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    workspaces = commands.add_parser(
        "workspaces",
        help="List local workspace IDs for use with prepare and run.",
    )
    workspaces.add_argument("--database", type=Path, default=None)

    episodes = commands.add_parser(
        "episodes",
        help="List eligible conversation IDs and deterministic episode numbers.",
    )
    episodes.add_argument("--database", type=Path, default=None)
    episodes.add_argument("--workspace-id", required=True)
    episodes.add_argument("--limit", type=int, default=50)

    runs = commands.add_parser(
        "runs",
        help="List completed saved semantic runs for explicit case-to-run mapping.",
    )
    runs.add_argument("--database", type=Path, default=None)
    runs.add_argument("--workspace-id", required=True)
    runs.add_argument("--conversation-id", default=None)
    runs.add_argument("--limit", type=int, default=100)

    prepare = commands.add_parser(
        "prepare",
        help="Create a private annotation scaffold from a case-selection manifest.",
    )
    prepare.add_argument("--database", type=Path, default=None)
    prepare.add_argument("--workspace-id", required=True)
    prepare.add_argument("--selection", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)

    validate = commands.add_parser(
        "validate",
        help="Validate a completed or partially annotated dataset manifest.",
    )
    validate.add_argument("--dataset", type=Path, required=True)

    run = commands.add_parser(
        "run",
        help="Evaluate explicit saved semantic runs against complete human adjudications.",
    )
    run.add_argument("--database", type=Path, default=None)
    run.add_argument("--workspace-id", required=True)
    run.add_argument("--dataset", type=Path, required=True)
    run.add_argument("--runs", type=Path, required=True)
    run.add_argument("--adjudications", type=Path, required=True)
    run.add_argument("--split", choices=("development", "holdout"), required=True)
    run.add_argument("--output", type=Path, required=True)
    return parser


def _print_dataset_summary(dataset: Any) -> None:
    split_counts = Counter(case.split for case in dataset.cases)
    category_counts = Counter(case.pilot_category for case in dataset.cases)
    print(f"Dataset: {dataset.dataset_id} (version {dataset.dataset_version})")
    print(f"Annotation schema: {dataset.annotation_schema_version}")
    print(f"Cases: {len(dataset.cases):,}")
    print("Splits:")
    for split in ("development", "holdout"):
        print(f"  {split}: {split_counts.get(split, 0):,}")
    print("Pilot categories:")
    for category, count in sorted(category_counts.items()):
        print(f"  {category}: {count:,}")


def _run_workspaces(database_path: Path) -> int:
    database = Database(database_path)
    with closing(database.connect()) as connection:
        connection.execute("PRAGMA query_only = ON")
        rows = connection.execute(
            "SELECT id,name,created_at FROM workspaces ORDER BY created_at,id"
        ).fetchall()
    if not rows:
        print("No workspaces exist in this database.", file=sys.stderr)
        return 2
    print("Local MOSAIC workspaces")
    for row in rows:
        print(f"{row['id']}\t{row['name']}")
    return 0


def _run_episodes(database_path: Path, *, workspace_id: str, limit: int) -> int:
    if limit < 1 or limit > 500:
        raise ValueError("Episode inventory limit must be between 1 and 500")

    database = Database(database_path)
    with closing(database.connect()) as connection:
        connection.execute("PRAGMA query_only = ON")
        rows = connection.execute(
            """SELECT
                   c.id,c.title,c.provider,c.source_artifact_id,
                   s.retention_state,s.parse_status
               FROM conversations c
               JOIN source_artifacts s
                 ON s.id=c.source_artifact_id AND s.workspace_id=c.workspace_id
               WHERE c.workspace_id=?
               ORDER BY c.id""",
            (workspace_id,),
        ).fetchall()

    eligible_count = 0
    excluded_count = 0
    listed_count = 0
    policies_by_provider: dict[str, dict[str, bool]] = {}
    print("Eligible local evaluation episodes")
    for row in rows:
        provider = str(row["provider"] or "")
        policy = policies_by_provider.get(provider)
        if policy is None:
            policy = get_policy_flags(database, workspace_id, provider)
            policies_by_provider[provider] = policy
        if (
            row["retention_state"] != "retain"
            or row["parse_status"] not in {"complete", "partial"}
            or not policy["allow_store"]
            or not policy["allow_derive"]
        ):
            excluded_count += 1
            continue

        if listed_count >= limit:
            eligible_count += 1
            continue
        conversation_id = str(row["id"])
        conversation = get_conversation(database, conversation_id)
        if conversation is None or conversation.get("workspace_id") != workspace_id:
            excluded_count += 1
            continue
        eligible_count += 1
        episodes = segment_messages(conversation["messages"])
        message_by_id = {
            str(message["id"]): message
            for message in conversation["messages"]
        }
        title = " ".join(str(row["title"] or "Untitled conversation").split())[:100]
        print(
            f"{conversation_id}\t{provider}\t{title}\t"
            f"{len(episodes)} episode(s)\t{len(conversation['messages'])} message(s)"
        )
        for episode in episodes:
            sequences = [
                int(message_by_id[str(message_id)]["sequence_no"])
                for message_id in episode["message_ids"]
                if str(message_id) in message_by_id
            ]
            if not sequences:
                continue
            print(
                f"  episode={int(episode['episode_no'])} "
                f"messages={len(episode['message_ids'])} "
                f"sequence={min(sequences)}-{max(sequences)}"
            )
        listed_count += 1

    print(
        f"Listed {listed_count} conversation(s) (limit {limit}); "
        f"{eligible_count} eligible conversation(s), {excluded_count} excluded."
    )
    print("Transcript text is not displayed. Use the listed IDs and episode numbers in a selection manifest.")
    return 0




def _run_saved_runs(
    database_path: Path,
    *,
    workspace_id: str,
    conversation_id: str | None,
    limit: int,
) -> int:
    """List completed semantic runs without reading or printing output content."""

    if limit < 1 or limit > 1_000:
        raise ValueError("Saved-run inventory limit must be between 1 and 1000")
    database = Database(database_path)
    with closing(database.connect()) as connection:
        connection.execute("PRAGMA query_only = ON")
        rows = connection.execute(
            """SELECT
                   sr.id,sr.conversation_id,sr.episode_id,sr.status,sr.created_at,
                   sr.model_label,sr.model_version,sr.prompt_version,
                   sr.segmentation_version,sr.output_hash,
                   c.title,c.provider,
                   ep.title AS episode_title,ep.metadata_json,
                   s.retention_state,s.parse_status
               FROM semantic_runs sr
               JOIN conversations c
                 ON c.id=sr.conversation_id AND c.workspace_id=sr.workspace_id
               JOIN episodes ep
                 ON ep.id=sr.episode_id AND ep.conversation_id=sr.conversation_id
               JOIN source_artifacts s
                 ON s.id=c.source_artifact_id AND s.workspace_id=c.workspace_id
               WHERE sr.workspace_id=?
                 AND (? IS NULL OR sr.conversation_id=?)
               ORDER BY sr.created_at DESC,sr.id
               LIMIT ?""",
            (workspace_id, conversation_id, conversation_id, limit * 5),
        ).fetchall()

    policies_by_provider: dict[str, dict[str, bool]] = {}
    listed = 0
    excluded = 0
    print("Eligible completed semantic runs")
    for row in rows:
        provider = str(row["provider"] or "")
        policy = policies_by_provider.get(provider)
        if policy is None:
            policy = get_policy_flags(database, workspace_id, provider)
            policies_by_provider[provider] = policy
        if (
            row["status"] not in {"completed", "superseded"}
            or row["retention_state"] != "retain"
            or row["parse_status"] not in {"complete", "partial"}
            or not policy["allow_store"]
            or not policy["allow_derive"]
        ):
            excluded += 1
            continue
        metadata: dict[str, Any] = {}
        try:
            parsed = json.loads(str(row["metadata_json"] or "{}"))
            if isinstance(parsed, dict):
                metadata = parsed
        except json.JSONDecodeError:
            metadata = {}
        episode_no = metadata.get("episode_no", "unknown")
        conversation_title = " ".join(str(row["title"] or "Untitled conversation").split())[:80]
        episode_title = " ".join(str(row["episode_title"] or "Untitled episode").split())[:80]
        print(
            f"run_id={row['id']} conversation_id={row['conversation_id']} "
            f"episode_no={episode_no} episode_id={row['episode_id']} "
            f"status={row['status']} model={row['model_label']} "
            f"model_version={row['model_version']} created_at={row['created_at']}"
        )
        print(f"  conversation={conversation_title} episode={episode_title}")
        listed += 1
        if listed >= limit:
            break

    print(
        f"Listed {listed} saved run(s); {excluded} ineligible run(s) excluded. "
        "Output text is not displayed."
    )
    return 0

def _run_prepare(args: argparse.Namespace) -> int:
    database = Database(_database_path(args.database))
    output = _validate_output_path(args.output, database=database, reports=False)
    selection = load_evaluation_selection(args.selection)
    dataset = prepare_evaluation_dataset(
        database,
        workspace_id=args.workspace_id,
        selection=selection,
    )
    _write_private_json(output, dataset.model_dump_json(indent=2))
    _print_dataset_summary(dataset)
    print(f"Private annotation scaffold: {output}")
    print("Next: annotate each case with source-grounded records and reviewer IDs.")
    return 0


def _run_validate(args: argparse.Namespace) -> int:
    dataset = load_dataset_manifest(args.dataset)
    _print_dataset_summary(dataset)
    draft_count = sum(case.review_status == "draft" for case in dataset.cases)
    reviewed_count = sum(case.review_status == "reviewed" for case in dataset.cases)
    adjudicated_count = sum(case.review_status == "adjudicated" for case in dataset.cases)
    print(
        "Review states: "
        f"draft={draft_count:,}, reviewed={reviewed_count:,}, adjudicated={adjudicated_count:,}"
    )
    print("Dataset manifest is valid. Source evidence is rechecked when saved runs are evaluated.")
    return 0


def _run_evaluation(args: argparse.Namespace) -> int:
    database = Database(_database_path(args.database))
    dataset = load_dataset_manifest(args.dataset)
    run_mapping = _load_run_mapping(args.runs)
    adjudications = _load_adjudications(args.adjudications)
    report = evaluate_saved_dataset(
        database,
        workspace_id=args.workspace_id,
        dataset=dataset,
        semantic_run_ids=run_mapping,
        adjudications=adjudications,
        split=args.split,
    )
    output = _validate_output_path(args.output, database=database, reports=True)
    _write_private_json(output, report.model_dump_json(indent=2))
    print(f"Evaluation report: {report.report_id}")
    print(f"Dataset: {report.dataset_id} ({report.dataset_version})")
    print(f"Split: {report.split}")
    print(f"Cases: {report.case_count:,}")
    print(
        f"Record micro P/R/F1: {report.overall.precision:.3f}/"
        f"{report.overall.recall:.3f}/{report.overall.f1:.3f}"
    )
    if report.macro_f1 is not None:
        print(f"Record-type macro-F1: {report.macro_f1:.3f}")
    print("Pilot-category F1:")
    for category, score in sorted(report.pilot_category_scores.items()):
        print(f"  {category}: {score.f1:.3f}")
    print(f"Private report: {output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run one local evaluation command and return its process exit code."""

    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "workspaces":
            return _run_workspaces(_database_path(args.database))
        if args.command == "episodes":
            return _run_episodes(
                _database_path(args.database),
                workspace_id=args.workspace_id,
                limit=args.limit,
            )
        if args.command == "runs":
            return _run_saved_runs(
                _database_path(args.database),
                workspace_id=args.workspace_id,
                conversation_id=args.conversation_id,
                limit=args.limit,
            )
        if args.command == "prepare":
            return _run_prepare(args)
        if args.command == "validate":
            return _run_validate(args)
        if args.command == "run":
            return _run_evaluation(args)
        parser.error("Unknown command")
    except (
        EvaluationDatasetLoadError,
        FileExistsError,
        LookupError,
        PermissionError,
        OSError,
        ValueError,
    ) as exc:
        print(f"Semantic evaluation stopped: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
