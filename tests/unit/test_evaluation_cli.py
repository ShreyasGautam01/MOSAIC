from __future__ import annotations

import json
from pathlib import Path

import pytest

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.evaluation.annotations import load_dataset_manifest
from mosaic.evaluation.cli import main
from mosaic.evaluation.contracts import (
    CaseAdjudication,
    CaseAnnotation,
    EvaluationCaseSelection,
    EvaluationDataset,
    EvaluationSelection,
    RecordMatch,
    ReferenceEvidence,
    ReferenceRecord,
)
from mosaic.repositories import get_conversation, ensure_default_workspace
from mosaic.services import chatgpt_archive_import, semantic_archive
from mosaic.semantic.contracts import EpisodeAnalysisSubmission, EvidenceReference, SemanticAssertion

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



def test_run_command_exports_private_report_without_database_mutation(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import asyncio
    from dataclasses import replace
    from datetime import datetime, timezone

    workspace_id, source_artifact_id = _import_source(database, settings, chatgpt_zip)
    with database.connect() as connection:
        conversation_id = str(connection.execute(
            "SELECT id FROM conversations WHERE source_artifact_id=? ORDER BY id LIMIT 1",
            (source_artifact_id,),
        ).fetchone()["id"])
        source_sha256 = str(connection.execute(
            "SELECT sha256 FROM source_artifacts WHERE id=?",
            (source_artifact_id,),
        ).fetchone()["sha256"])

    conversation = get_conversation(database, conversation_id)
    assert conversation is not None
    first_episode = segment_messages(conversation["messages"])[0]
    message_by_id = {
        str(message["id"]): message
        for message in conversation["messages"]
    }
    assistant_message = next(
        message for message_id in first_episode["message_ids"]
        if (message := message_by_id[str(message_id)])["role"] == "assistant"
    )
    assistant_message_id = str(assistant_message["id"])
    exact_statement = str(assistant_message["content_text"])
    summary = "The assistant gives procedural guidance about SQLite indexing."
    analysis = EpisodeAnalysisSubmission(
        episode_summary=summary,
        assertions=[SemanticAssertion(
            assertion_text=exact_statement,
            speaker_role="assistant",
            speech_act="proposed",
            interpretation_class="explicit",
            evidence=[EvidenceReference(
                source_type="message",
                message_id=assistant_message_id,
                stance="supports",
                exact_span=exact_statement,
            )],
        )],
    )

    async def fake_analyse(_settings: Settings, _prompt: str) -> EpisodeAnalysisSubmission:
        return analysis

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", fake_analyse)
    outcome = asyncio.run(
        semantic_archive.execute_semantic_archive_analysis(
            database,
            replace(settings, ollama_model="fixture-local-model"),
            workspace_id=workspace_id,
            source_artifact_id=source_artifact_id,
            confirm_semantic_analysis=True,
            max_episodes=1,
        )
    )
    assert outcome.completed_episodes == 1

    with database.connect() as connection:
        run_id = str(connection.execute(
            """SELECT id FROM semantic_runs
               WHERE workspace_id=? AND conversation_id=? ORDER BY created_at,id LIMIT 1""",
            (workspace_id, conversation_id),
        ).fetchone()["id"])

    case = CaseAnnotation(
        case_id="cli-run-case-01",
        conversation_id=conversation_id,
        episode_no=1,
        episode_message_ids=[str(value) for value in first_episode["message_ids"]],
        split="development",
        pilot_category="technical_problem_solving",
        source_sha256=source_sha256,
        review_status="reviewed",
        reviewer_ids=["annotator-1"],
        records=[
            ReferenceRecord(
                record_id="reference-summary-01",
                record_type="episode_summary",
                content=summary,
                interpretation_class="inferred",
                evidence=[ReferenceEvidence(
                    source_type="message",
                    message_id=assistant_message_id,
                    exact_span=exact_statement,
                )],
            ),
            ReferenceRecord(
                record_id="reference-assertion-01",
                record_type="assertion",
                content=exact_statement,
                interpretation_class="explicit",
                speaker_role="assistant",
                labels={"speech_act": "proposed"},
                evidence=[ReferenceEvidence(
                    source_type="message",
                    message_id=assistant_message_id,
                    exact_span=exact_statement,
                )],
            ),
        ],
    )
    dataset = EvaluationDataset(
        dataset_id="cli-run-pilot",
        dataset_version="1.0.0",
        annotation_schema_version="1.2",
        created_at=datetime(2026, 12, 27, tzinfo=timezone.utc),
        cases=[case],
    )
    dataset_path = settings.data_dir / "evaluation" / "semantic" / "dataset.json"
    dataset_path.parent.mkdir(parents=True, exist_ok=True)
    dataset_path.write_text(dataset.model_dump_json(indent=2), encoding="utf-8")
    run_map_path = dataset_path.parent / "runs-development.json"
    run_map_path.write_text(
        json.dumps({"cli-run-case-01": run_id}),
        encoding="utf-8",
    )
    adjudication = CaseAdjudication(
        case_id="cli-run-case-01",
        semantic_run_id=run_id,
        review_protocol_version="1.0",
        reviewer_ids=["reviewer-1", "reviewer-2"],
        review_complete=True,
        matches=[
            RecordMatch(
                reference_record_id="reference-summary-01",
                prediction_id="episode_summary:0001",
            ),
            RecordMatch(
                reference_record_id="reference-assertion-01",
                prediction_id="assertion:0001",
            ),
        ],
    )
    adjudications_path = dataset_path.parent / "adjudications-development.json"
    adjudications_path.write_text(
        json.dumps([adjudication.model_dump(mode="json")]),
        encoding="utf-8",
    )

    output_path = (
        settings.data_dir
        / "evaluation"
        / "semantic"
        / "reports"
        / "development.json"
    )
    before = _table_counts(database)
    result = main([
        "run",
        "--database", str(database.path),
        "--workspace-id", workspace_id,
        "--dataset", str(dataset_path),
        "--runs", str(run_map_path),
        "--adjudications", str(adjudications_path),
        "--split", "development",
        "--output", str(output_path),
    ])
    after = _table_counts(database)

    assert result == 0
    assert output_path.is_file()
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["overall"]["f1"] == 1.0
    assert report["pilot_category_scores"]["technical_problem_solving"]["f1"] == 1.0
    assert report["semantic_run_ids"] == [run_id]
    assert before == after
    assert "Private report" in capsys.readouterr().out



def test_episodes_command_lists_ids_and_boundaries_without_transcript_text(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workspace_id, source_artifact_id = _import_source(database, settings, chatgpt_zip)
    with database.connect() as connection:
        conversation_id = str(connection.execute(
            "SELECT id FROM conversations WHERE source_artifact_id=? ORDER BY id LIMIT 1",
            (source_artifact_id,),
        ).fetchone()["id"])
    before = _table_counts(database)

    result = main([
        "episodes",
        "--database", str(database.path),
        "--workspace-id", workspace_id,
        "--limit", "1",
    ])

    after = _table_counts(database)
    output = capsys.readouterr().out
    assert result == 0
    assert conversation_id in output
    assert "episode=1" in output
    assert "message(s)" in output
    assert "How should I index a SQLite table?" not in output
    assert before == after


def test_episodes_command_rejects_unbounded_inventory_limit(
    database: Database,
) -> None:
    result = main([
        "episodes",
        "--database", str(database.path),
        "--workspace-id", "workspace-id",
        "--limit", "501",
    ])
    assert result == 2



def test_runs_command_lists_saved_run_without_semantic_output_or_database_mutation(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import asyncio
    from dataclasses import replace

    workspace_id, source_artifact_id = _import_source(database, settings, chatgpt_zip)
    with database.connect() as connection:
        conversation_id = str(connection.execute(
            "SELECT id FROM conversations WHERE source_artifact_id=? ORDER BY id LIMIT 1",
            (source_artifact_id,),
        ).fetchone()["id"])
        source_sha256 = str(connection.execute(
            "SELECT sha256 FROM source_artifacts WHERE id=?",
            (source_artifact_id,),
        ).fetchone()["sha256"])
    conversation = get_conversation(database, conversation_id)
    assert conversation is not None

    async def fake_analyse(_settings: Settings, _prompt: str) -> EpisodeAnalysisSubmission:
        return EpisodeAnalysisSubmission(
            episode_summary="Private model output must not be printed by the inventory."
        )

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", fake_analyse)
    outcome = asyncio.run(
        semantic_archive.execute_semantic_archive_analysis(
            database,
            replace(settings, ollama_model="fixture-local-model"),
            workspace_id=workspace_id,
            source_artifact_id=source_artifact_id,
            confirm_semantic_analysis=True,
            max_episodes=1,
        )
    )
    assert outcome.completed_episodes == 1

    with database.connect() as connection:
        run_id = str(connection.execute(
            """SELECT id FROM semantic_runs
               WHERE workspace_id=? AND conversation_id=? ORDER BY created_at,id LIMIT 1""",
            (workspace_id, conversation_id),
        ).fetchone()["id"])
    before = _table_counts(database)

    result = main([
        "runs",
        "--database", str(database.path),
        "--workspace-id", workspace_id,
        "--conversation-id", conversation_id,
        "--limit", "10",
    ])

    after = _table_counts(database)
    output = capsys.readouterr().out
    assert result == 0
    assert f"run_id={run_id}" in output
    assert f"conversation_id={conversation_id}" in output
    assert "episode_no=1" in output
    assert "Private model output must not be printed" not in output
    assert source_sha256 not in output
    assert before == after


def test_runs_command_rejects_unbounded_inventory_limit(database: Database) -> None:
    result = main([
        "runs",
        "--database", str(database.path),
        "--workspace-id", "workspace-id",
        "--limit", "1001",
    ])
    assert result == 2
