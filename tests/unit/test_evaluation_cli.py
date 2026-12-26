from __future__ import annotations

from pathlib import Path

import pytest

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.evaluation.annotations import load_dataset_manifest
from mosaic.evaluation.cli import main
from mosaic.evaluation.contracts import EvaluationCaseSelection, EvaluationSelection
from mosaic.repositories import get_conversation, ensure_default_workspace
from mosaic.services import chatgpt_archive_import
from mosaic.semantic.segmentation import segment_messages

FIXTURE_PATH = (
    Path(__file__).parents[1]
    / "fixtures"
    / "semantic_evaluation_dataset.json"
)


def _import_source(
    database: Database,
    settings: Settings,
    archive_bytes: bytes,
) -> tuple[str, str]:
    workspace_id = ensure_default_workspace(database)
    archive_path = settings.data_dir.parent / "evaluation-cli-fixture.zip"
    archive_path.write_bytes(archive_bytes)
    outcome = chatgpt_archive_import.execute_chatgpt_archive_import(
        database,
        settings,
        workspace_id=workspace_id,
        archive_path=archive_path,
        confirm_local_storage=True,
        enable_local_indexing=False,
        enable_semantic_analysis=True,
        enable_strategy_analysis=True,
    )
    return workspace_id, outcome.source_artifact_id


def _table_counts(database: Database) -> dict[str, int]:
    table_names = (
        "conversations",
        "messages",
        "semantic_runs",
        "semantic_observations",
        "semantic_observation_evidence",
        "knowledge_items",
        "audit_events",
        "processing_jobs",
    )
    with database.connect() as connection:
        return {
            table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in table_names
        }


def test_validate_command_accepts_synthetic_dataset(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate", "--dataset", str(FIXTURE_PATH)]) == 0
    output = capsys.readouterr().out
    assert "synthetic-semantic-pilot" in output
    assert "technical_problem_solving" in output


def test_prepare_command_creates_private_source_id_scaffold_without_transcript_text(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workspace_id, source_artifact_id = _import_source(database, settings, chatgpt_zip)
    with database.connect() as connection:
        conversation_id = str(connection.execute(
            "SELECT id FROM conversations WHERE source_artifact_id=? ORDER BY id LIMIT 1",
            (source_artifact_id,),
        ).fetchone()["id"])
    conversation = get_conversation(database, conversation_id)
    assert conversation is not None
    first_episode = segment_messages(conversation["messages"])[0]
    selection = EvaluationSelection(
        dataset_id="local-pilot",
        dataset_version="1.0.0",
        cases=[EvaluationCaseSelection(
            case_id="pilot-technical-01",
            conversation_id=conversation_id,
            episode_no=1,
            split="development",
            pilot_category="technical_problem_solving",
        )],
    )
    selection_path = tmp_path / "selection.json"
    selection_path.write_text(selection.model_dump_json(indent=2), encoding="utf-8")
    output_path = settings.data_dir / "evaluation" / "semantic" / "local-pilot.json"
    before = _table_counts(database)

    result = main([
        "prepare",
        "--database", str(database.path),
        "--workspace-id", workspace_id,
        "--selection", str(selection_path),
        "--output", str(output_path),
    ])

    after = _table_counts(database)
    assert result == 0
    assert output_path.is_file()
    dataset = load_dataset_manifest(output_path)
    case = dataset.cases[0]
    assert case.case_id == "pilot-technical-01"
    assert case.pilot_category == "technical_problem_solving"
    assert case.episode_message_ids == [str(value) for value in first_episode["message_ids"]]
    assert case.records == []
    assert case.review_status == "draft"
    serialized = output_path.read_text(encoding="utf-8")
    assert "How should I index a SQLite table?" not in serialized
    assert before == after
    assert "Private annotation scaffold" in capsys.readouterr().out


def test_prepare_command_rejects_output_outside_private_evaluation_directory(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    tmp_path: Path,
) -> None:
    workspace_id, source_artifact_id = _import_source(database, settings, chatgpt_zip)
    with database.connect() as connection:
        conversation_id = str(connection.execute(
            "SELECT id FROM conversations WHERE source_artifact_id=? ORDER BY id LIMIT 1",
            (source_artifact_id,),
        ).fetchone()["id"])
    selection = EvaluationSelection(
        dataset_id="local-pilot",
        dataset_version="1.0.0",
        cases=[EvaluationCaseSelection(
            case_id="pilot-technical-01",
            conversation_id=conversation_id,
            episode_no=1,
            split="development",
            pilot_category="technical_problem_solving",
        )],
    )
    selection_path = tmp_path / "selection.json"
    selection_path.write_text(selection.model_dump_json(), encoding="utf-8")
    outside_path = tmp_path / "public-report.json"

    result = main([
        "prepare",
        "--database", str(database.path),
        "--workspace-id", workspace_id,
        "--selection", str(selection_path),
        "--output", str(outside_path),
    ])

    assert result == 2
    assert not outside_path.exists()


def test_workspaces_command_lists_existing_workspace_read_only(
    database: Database,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workspace_id = ensure_default_workspace(database)
    before = _table_counts(database)

    result = main(["workspaces", "--database", str(database.path)])

    after = _table_counts(database)
    assert result == 0
    assert workspace_id in capsys.readouterr().out
    assert before == after
