from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.evaluation.contracts import (
    CaseAdjudication,
    CaseAnnotation,
    EvaluationDataset,
    RecordMatch,
    ReferenceEvidence,
    ReferenceRecord,
)
from mosaic.evaluation.integration import (
    evaluate_saved_dataset,
    load_saved_evaluation_inputs,
)
from mosaic.repositories import ensure_default_workspace, get_conversation
from mosaic.services import chatgpt_archive_import, semantic_archive
from mosaic.semantic.contracts import EpisodeAnalysisSubmission, EvidenceReference, SemanticAssertion
from mosaic.semantic.segmentation import segment_messages


def _import_source(
    database: Database,
    settings: Settings,
    archive_bytes: bytes,
) -> tuple[str, str]:
    workspace_id = ensure_default_workspace(database)
    archive_path = settings.data_dir.parent / "evaluation-integration-fixture.zip"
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


def _database_counts(database: Database) -> dict[str, int]:
    tables = (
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
            for table in tables
        }


def test_saved_semantic_run_can_be_evaluated_without_database_mutation(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    episodes = segment_messages(conversation["messages"])
    first_episode = episodes[0]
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
    analysis = EpisodeAnalysisSubmission(
        episode_summary="The assistant recommends inspecting the SQLite query plan.",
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
    calls = {"count": 0}

    async def fake_analyse(_settings: Settings, _prompt: str) -> EpisodeAnalysisSubmission:
        calls["count"] += 1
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
    assert calls["count"] == 1

    case = CaseAnnotation(
        case_id="evaluation-case-1",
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
                record_id="reference-summary-1",
                record_type="episode_summary",
                content="The assistant recommends inspecting the SQLite query plan.",
                interpretation_class="inferred",
                evidence=[ReferenceEvidence(
                    source_type="message",
                    message_id=str(first_episode["message_ids"][0]),
                    exact_span=str(message_by_id[str(first_episode["message_ids"][0])]["content_text"]),
                )],
            ),
            ReferenceRecord(
                record_id="reference-assertion-1",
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
        dataset_id="saved-run-integration",
        dataset_version="1.0.0",
        annotation_schema_version="1.2",
        created_at=datetime(2026, 12, 27, tzinfo=timezone.utc),
        cases=[case],
    )
    with database.connect() as connection:
        run_row = connection.execute(
            """SELECT id,output_hash FROM semantic_runs
               WHERE workspace_id=? AND conversation_id=?
               ORDER BY created_at,id LIMIT 1""",
            (workspace_id, conversation_id),
        ).fetchone()
    assert run_row is not None
    semantic_run_id = str(run_row["id"])
    adjudication = CaseAdjudication(
        case_id=case.case_id,
        semantic_run_id=semantic_run_id,
        review_protocol_version="1.0",
        reviewer_ids=["reviewer-1", "reviewer-2"],
        review_complete=True,
        matches=[
            RecordMatch(
                reference_record_id="reference-summary-1",
                prediction_id="episode_summary:0001",
            ),
            RecordMatch(
                reference_record_id="reference-assertion-1",
                prediction_id="assertion:0001",
            ),
        ],
    )

    before = _database_counts(database)
    inputs = load_saved_evaluation_inputs(
        database,
        workspace_id=workspace_id,
        dataset=dataset,
        semantic_run_ids={case.case_id: semantic_run_id},
        split="development",
    )
    report = evaluate_saved_dataset(
        database,
        workspace_id=workspace_id,
        dataset=dataset,
        semantic_run_ids={case.case_id: semantic_run_id},
        adjudications=[adjudication],
        split="development",
    )
    after = _database_counts(database)

    assert inputs.predictions[0].semantic_run_id == semantic_run_id
    assert inputs.predictions[0].output_sha256 == str(run_row["output_hash"])
    assert report.overall.f1 == 1.0
    assert report.evidence_validity.rate == 1.0
    assert report.exact_span_validity.rate == 1.0
    assert report.evidence_locator_scores.recall == 0.5
    assert report.semantic_run_ids == [semantic_run_id]
    assert before == after


def test_saved_run_loader_rejects_source_fingerprint_mismatch(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace_id, source_artifact_id = _import_source(database, settings, chatgpt_zip)
    with database.connect() as connection:
        conversation_id = str(connection.execute(
            "SELECT id FROM conversations WHERE source_artifact_id=? ORDER BY id LIMIT 1",
            (source_artifact_id,),
        ).fetchone()["id"])
    conversation = get_conversation(database, conversation_id)
    assert conversation is not None
    episodes = segment_messages(conversation["messages"])
    first_episode = episodes[0]
    analysis = EpisodeAnalysisSubmission(episode_summary="A bounded saved summary.")

    async def fake_analyse(_settings: Settings, _prompt: str) -> EpisodeAnalysisSubmission:
        return analysis

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", fake_analyse)
    asyncio.run(
        semantic_archive.execute_semantic_archive_analysis(
            database,
            replace(settings, ollama_model="fixture-local-model"),
            workspace_id=workspace_id,
            source_artifact_id=source_artifact_id,
            confirm_semantic_analysis=True,
            max_episodes=1,
        )
    )
    with database.connect() as connection:
        run_id = str(connection.execute(
            """SELECT id FROM semantic_runs
               WHERE workspace_id=? AND conversation_id=? ORDER BY created_at,id LIMIT 1""",
            (workspace_id, conversation_id),
        ).fetchone()["id"])

    source_sha256 = "f" * 64
    case = CaseAnnotation(
        case_id="evaluation-case-mismatch",
        conversation_id=conversation_id,
        episode_no=1,
        episode_message_ids=[str(value) for value in first_episode["message_ids"]],
        split="development",
        pilot_category="technical_problem_solving",
        source_sha256=source_sha256,
        review_status="reviewed",
        reviewer_ids=["annotator-1"],
        records=[],
    )
    dataset = EvaluationDataset(
        dataset_id="saved-run-source-mismatch",
        dataset_version="1.0.0",
        created_at=datetime(2026, 12, 27, tzinfo=timezone.utc),
        cases=[case],
    )

    with pytest.raises(ValueError, match="Source fingerprint changed"):
        load_saved_evaluation_inputs(
            database,
            workspace_id=workspace_id,
            dataset=dataset,
            semantic_run_ids={case.case_id: run_id},
            split="development",
        )


def test_saved_run_loader_rechecks_current_derivation_permission(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace_id, source_artifact_id = _import_source(database, settings, chatgpt_zip)
    with database.connect() as connection:
        conversation_id = str(connection.execute(
            "SELECT id FROM conversations WHERE source_artifact_id=? ORDER BY id LIMIT 1",
            (source_artifact_id,),
        ).fetchone()["id"])
        provider = str(connection.execute(
            "SELECT provider FROM conversations WHERE id=?",
            (conversation_id,),
        ).fetchone()["provider"])
    conversation = get_conversation(database, conversation_id)
    assert conversation is not None
    first_episode = segment_messages(conversation["messages"])[0]

    async def fake_analyse(_settings: Settings, _prompt: str) -> EpisodeAnalysisSubmission:
        return EpisodeAnalysisSubmission(episode_summary="A saved summary.")

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", fake_analyse)
    asyncio.run(
        semantic_archive.execute_semantic_archive_analysis(
            database,
            replace(settings, ollama_model="fixture-local-model"),
            workspace_id=workspace_id,
            source_artifact_id=source_artifact_id,
            confirm_semantic_analysis=True,
            max_episodes=1,
        )
    )
    with database.connect() as connection:
        run_id = str(connection.execute(
            """SELECT id FROM semantic_runs
               WHERE workspace_id=? AND conversation_id=? ORDER BY created_at,id LIMIT 1""",
            (workspace_id, conversation_id),
        ).fetchone()["id"])
        connection.execute(
            """UPDATE provider_policies SET allow_derive=0
               WHERE workspace_id=? AND provider=? AND product='consumer_chat'""",
            (workspace_id, provider),
        )
        source_sha256 = str(connection.execute(
            "SELECT sha256 FROM source_artifacts WHERE id=?",
            (source_artifact_id,),
        ).fetchone()["sha256"])

    case = CaseAnnotation(
        case_id="evaluation-case-permission",
        conversation_id=conversation_id,
        episode_no=1,
        episode_message_ids=[str(value) for value in first_episode["message_ids"]],
        split="development",
        pilot_category="technical_problem_solving",
        source_sha256=source_sha256,
        review_status="reviewed",
        reviewer_ids=["annotator-1"],
        records=[],
    )
    dataset = EvaluationDataset(
        dataset_id="saved-run-permission",
        dataset_version="1.0.0",
        created_at=datetime(2026, 12, 27, tzinfo=timezone.utc),
        cases=[case],
    )

    with pytest.raises(PermissionError, match="permissions are required"):
        load_saved_evaluation_inputs(
            database,
            workspace_id=workspace_id,
            dataset=dataset,
            semantic_run_ids={case.case_id: run_id},
            split="development",
        )



def test_saved_run_loader_rejects_changed_canonical_message_input(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    message_id = str(first_episode["message_ids"][0])

    async def fake_analyse(_settings: Settings, _prompt: str) -> EpisodeAnalysisSubmission:
        return EpisodeAnalysisSubmission(episode_summary="A saved summary.")

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", fake_analyse)
    asyncio.run(
        semantic_archive.execute_semantic_archive_analysis(
            database,
            replace(settings, ollama_model="fixture-local-model"),
            workspace_id=workspace_id,
            source_artifact_id=source_artifact_id,
            confirm_semantic_analysis=True,
            max_episodes=1,
        )
    )
    with database.connect() as connection:
        run_id = str(connection.execute(
            """SELECT id FROM semantic_runs
               WHERE workspace_id=? AND conversation_id=? ORDER BY created_at,id LIMIT 1""",
            (workspace_id, conversation_id),
        ).fetchone()["id"])
        connection.execute(
            "UPDATE messages SET content_text=content_text || ' changed' WHERE id=?",
            (message_id,),
        )

    case = CaseAnnotation(
        case_id="evaluation-case-input-changed",
        conversation_id=conversation_id,
        episode_no=1,
        episode_message_ids=[str(value) for value in first_episode["message_ids"]],
        split="development",
        pilot_category="technical_problem_solving",
        source_sha256=source_sha256,
        review_status="reviewed",
        reviewer_ids=["annotator-1"],
        records=[],
    )
    dataset = EvaluationDataset(
        dataset_id="saved-run-input-changed",
        dataset_version="1.0.0",
        created_at=datetime(2026, 12, 27, tzinfo=timezone.utc),
        cases=[case],
    )

    with pytest.raises(ValueError, match="source inputs or analysis permissions changed"):
        load_saved_evaluation_inputs(
            database,
            workspace_id=workspace_id,
            dataset=dataset,
            semantic_run_ids={case.case_id: run_id},
            split="development",
        )
