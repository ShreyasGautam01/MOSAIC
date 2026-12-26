"""Local CLI for preparing, validating and running semantic evaluation pilots."""

from __future__ import annotations

import argparse
import os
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


def _run_prepare(args: argparse.Namespace) -> int:
    database = Database(_database_path(args.database))
    selection = load_evaluation_selection(args.selection)
    dataset = prepare_evaluation_dataset(
        database,
        workspace_id=args.workspace_id,
        selection=selection,
    )
    output = _validate_output_path(args.output, database=database, reports=False)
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
