from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from mosaic.evaluation.contracts import (
    CaseAdjudication,
    ReferenceRecordType,
    CaseAnnotation,
    EvaluationDataset,
    PredictionCase,
    PredictionRecord,
    RecordMatch,
    ReferenceEvidence,
    ReferenceRecord,
)
from mosaic.evaluation.metrics import evaluate_case, evaluate_dataset
from mosaic.evaluation.predictions import prediction_case_from_analysis
from mosaic.semantic.contracts import (
    InterpretationClass,
    DecisionObservation,
    EpisodeAnalysisSubmission,
    EvidenceReference,
    InteractionObservation,
    OpenQuestionObservation,
    ReasoningObservation,
    SemanticAssertion,
)
from mosaic.schemas import KnowledgeCandidate, Role


SOURCE_HASH = "a" * 64
MESSAGE_TEXT = {
    "m-user": "How should I index a SQLite table?",
    "m-assistant": "Inspect the query plan before adding an index.",
}


def _reference_case(
    records: list[ReferenceRecord] | None = None,
    *,
    case_id: str = "case-1",
    source_sha256: str = SOURCE_HASH,
) -> CaseAnnotation:
    if records is None:
        records = [
            ReferenceRecord(
                record_id="ref-interaction",
                record_type="interaction_observation",
                content="The user asks how to index a SQLite table.",
                interpretation_class="explicit",
                speaker_role="user",
                labels={"event_type": "question", "question_category": "procedural"},
                evidence=[ReferenceEvidence(
                    source_type="message",
                    message_id="m-user",
                    exact_span="How should I index a SQLite table?",
                )],
            ),
            ReferenceRecord(
                record_id="ref-assertion",
                record_type="assertion",
                content="Inspect the query plan before adding an index.",
                interpretation_class="explicit",
                speaker_role="assistant",
                labels={"speech_act": "proposed"},
                evidence=[ReferenceEvidence(
                    source_type="message",
                    message_id="m-assistant",
                    exact_span="Inspect the query plan before adding an index.",
                )],
            ),
        ]
    return CaseAnnotation(
        case_id=case_id,
        conversation_id=f"conversation-{case_id}",
        episode_no=1,
        episode_message_ids=["m-user", "m-assistant"],
        split="development",
        pilot_category="technical_problem_solving",
        source_sha256=source_sha256,
        review_status="reviewed",
        reviewer_ids=["annotator-a"],
        records=records,
    )


def _prediction_record(
    prediction_id: str,
    record_type: ReferenceRecordType,
    content: str,
    *,
    interpretation_class: InterpretationClass = "explicit",
    speaker_role: Role | None = None,
    labels: dict[str, str] | None = None,
    evidence: list[EvidenceReference] | None = None,
    quoted_span: str | None = None,
) -> PredictionRecord:
    return PredictionRecord(
        prediction_id=prediction_id,
        record_type=record_type,
        content=content,
        interpretation_class=interpretation_class,
        speaker_role=speaker_role,
        labels=labels or {},
        evidence=evidence or [],
        quoted_span=quoted_span,
    )


def _prediction_case(
    records: list[PredictionRecord] | None = None,
    *,
    case_id: str = "case-1",
    source_sha256: str = SOURCE_HASH,
    semantic_run_id: str = "run-001",
) -> PredictionCase:
    if records is None:
        records = [
            _prediction_record(
                "interaction_observation:0001",
                "interaction_observation",
                "The user asks how to index a SQLite table.",
                speaker_role="user",
                labels={"event_type": "question", "question_category": "procedural"},
                evidence=[EvidenceReference(source_type="message", message_id="m-user")],
            ),
            _prediction_record(
                "assertion:0001",
                "assertion",
                "Inspect the query plan before adding an index.",
                speaker_role="assistant",
                labels={"speech_act": "proposed"},
                evidence=[EvidenceReference(
                    source_type="message",
                    message_id="m-assistant",
                    exact_span="Inspect the query plan before adding an index.",
                )],
            ),
        ]
    return PredictionCase(
        case_id=case_id,
        source_sha256=source_sha256,
        semantic_run_id=semantic_run_id,
        output_sha256="b" * 64,
        schema_version="1.0",
        prompt_version="episode_semantic_prompt_v2",
        segmentation_version="user_turn_boundary_v1",
        model_label="fixture-model",
        model_version="fixture-version",
        records=records,
    )


def _adjudication(
    matches: list[tuple[str, str]] | None = None,
    *,
    case_id: str = "case-1",
    semantic_run_id: str = "run-001",
) -> CaseAdjudication:
    pairs = matches if matches is not None else [
        ("ref-interaction", "interaction_observation:0001"),
        ("ref-assertion", "assertion:0001"),
    ]
    return CaseAdjudication(
        case_id=case_id,
        semantic_run_id=semantic_run_id,
        review_protocol_version="1.0",
        reviewer_ids=["reviewer-a", "reviewer-b"],
        review_complete=True,
        matches=[
            RecordMatch(reference_record_id=reference_id, prediction_id=prediction_id)
            for reference_id, prediction_id in pairs
        ],
    )


def test_perfect_adjudicated_case_has_perfect_record_and_dimension_scores() -> None:
    result = evaluate_case(
        _reference_case(),
        _prediction_case(),
        _adjudication(),
        message_text_by_id=MESSAGE_TEXT,
    )

    assert result.overall.true_positive == 2
    assert result.overall.false_positive == 0
    assert result.overall.false_negative == 0
    assert result.overall.f1 == 1.0
    assert result.interpretation_class_accuracy.rate == 1.0
    assert result.speaker_attribution_accuracy.rate == 1.0
    assert result.label_accuracy["event_type"].rate == 1.0
    assert result.label_accuracy["question_category"].rate == 1.0
    assert result.label_accuracy["speech_act"].rate == 1.0
    assert result.evidence_locator_scores.f1 == 1.0
    assert result.evidence_validity.rate == 1.0
    assert result.exact_span_validity.rate == 1.0
    assert result.unmatched_reference_ids == []
    assert result.unmatched_prediction_ids == []


def test_unmatched_reference_and_prediction_become_false_negative_and_false_positive() -> None:
    result = evaluate_case(
        _reference_case(),
        _prediction_case(),
        _adjudication([("ref-assertion", "assertion:0001")]),
        message_text_by_id=MESSAGE_TEXT,
    )

    assert result.overall.true_positive == 1
    assert result.overall.false_positive == 1
    assert result.overall.false_negative == 1
    assert result.unmatched_reference_ids == ["ref-interaction"]
    assert result.unmatched_prediction_ids == ["interaction_observation:0001"]


def test_extra_duplicate_prediction_is_counted_as_false_positive() -> None:
    predictions = _prediction_case().records
    predictions.append(_prediction_record(
        "assertion:0002",
        "assertion",
        "Inspect the query plan before adding an index.",
        speaker_role="assistant",
        labels={"speech_act": "proposed"},
        evidence=[EvidenceReference(source_type="message", message_id="m-assistant")],
    ))
    result = evaluate_case(
        _reference_case(),
        _prediction_case(predictions),
        _adjudication(),
        message_text_by_id=MESSAGE_TEXT,
    )

    assert result.record_type_scores["assertion"].true_positive == 1
    assert result.record_type_scores["assertion"].false_positive == 1
    assert result.overall.false_positive == 1


def test_semantic_match_does_not_hide_wrong_classification_or_attribution() -> None:
    predictions = _prediction_case().records
    assertion = predictions[1]
    predictions[1] = assertion.model_copy(update={
        "interpretation_class": "inferred",
        "speaker_role": "user",
        "labels": {"speech_act": "reported"},
    })
    result = evaluate_case(
        _reference_case(),
        _prediction_case(predictions),
        _adjudication(),
        message_text_by_id=MESSAGE_TEXT,
    )

    assert result.overall.true_positive == 2
    assert result.interpretation_class_accuracy.rate == 0.5
    assert result.speaker_attribution_accuracy.rate == 0.5
    assert result.label_accuracy["speech_act"].rate == 0.0


def test_invalid_message_locator_is_counted_and_exact_span_is_not_valid() -> None:
    predictions = _prediction_case().records
    predictions[1] = predictions[1].model_copy(update={
        "evidence": [EvidenceReference(
            source_type="message",
            message_id="not-in-episode",
            exact_span="Inspect the query plan before adding an index.",
        )]
    })
    result = evaluate_case(
        _reference_case(),
        _prediction_case(predictions),
        _adjudication(),
        message_text_by_id=MESSAGE_TEXT,
    )

    assert result.evidence_locator_scores.true_positive == 1
    assert result.evidence_locator_scores.false_positive == 1
    assert result.evidence_locator_scores.false_negative == 1
    assert result.evidence_validity.rate == 0.5
    assert result.exact_span_validity.rate == 0.0


def test_wrong_exact_span_does_not_get_validated_by_semantic_similarity() -> None:
    predictions = _prediction_case().records
    predictions[1] = predictions[1].model_copy(update={
        "evidence": [EvidenceReference(
            source_type="message",
            message_id="m-assistant",
            exact_span="This sentence was never in the source.",
        )]
    })
    result = evaluate_case(
        _reference_case(),
        _prediction_case(predictions),
        _adjudication(),
        message_text_by_id=MESSAGE_TEXT,
    )

    assert result.evidence_validity.rate == 1.0
    assert result.exact_span_validity.rate == 0.0


def test_attachment_evidence_requires_current_extraction_and_episode_link() -> None:
    ref_records = [
        ReferenceRecord(
            record_id="ref-assertion",
            record_type="assertion",
            content="An attached document recommends indexing the filter column.",
            interpretation_class="explicit",
            speaker_role="assistant",
            labels={"speech_act": "reported"},
            evidence=[ReferenceEvidence(
                source_type="attachment_text",
                attachment_asset_id="asset-1",
                attachment_extraction_id="extract-1",
                exact_span="Index the column used in the filter.",
            )],
        )
    ]
    reference = _reference_case(ref_records)
    predicted = _prediction_case([
        _prediction_record(
            "assertion:0001",
            "assertion",
            "An attached document recommends indexing the filter column.",
            speaker_role="assistant",
            labels={"speech_act": "reported"},
            evidence=[EvidenceReference(
                source_type="attachment_text",
                attachment_asset_id="asset-1",
                attachment_extraction_id="extract-1",
                exact_span="Index the column used in the filter.",
            )],
        )
    ])
    adjudication = _adjudication([("ref-assertion", "assertion:0001")])
    result = evaluate_case(
        reference,
        predicted,
        adjudication,
        message_text_by_id=MESSAGE_TEXT,
        attachment_text_by_id={
            ("asset-1", "extract-1"): "Index the column used in the filter."
        },
        attachment_message_ids_by_id={
            ("asset-1", "extract-1"): {"m-user"}
        },
    )
    assert result.evidence_validity.rate == 1.0
    assert result.exact_span_validity.rate == 1.0


def test_attachment_evidence_outside_episode_is_invalid() -> None:
    reference = _reference_case([
        ReferenceRecord(
            record_id="ref-assertion",
            record_type="assertion",
            content="The attachment states a recommendation.",
            interpretation_class="explicit",
            speaker_role="assistant",
            labels={"speech_act": "reported"},
            evidence=[ReferenceEvidence(
                source_type="attachment_text",
                attachment_asset_id="reference-asset",
                attachment_extraction_id="reference-extract",
                exact_span="Index the column used in the filter.",
            )],
        )
    ])
    predicted = _prediction_case([
        _prediction_record(
            "assertion:0001",
            "assertion",
            "The attachment states a recommendation.",
            speaker_role="assistant",
            labels={"speech_act": "reported"},
            evidence=[EvidenceReference(
                source_type="attachment_text",
                attachment_asset_id="prediction-asset",
                attachment_extraction_id="prediction-extract",
                exact_span="Index the column used in the filter.",
            )],
        )
    ])
    result = evaluate_case(
        reference,
        predicted,
        _adjudication([("ref-assertion", "assertion:0001")]),
        message_text_by_id=MESSAGE_TEXT,
        attachment_text_by_id={
            ("reference-asset", "reference-extract"): "Index the column used in the filter.",
            ("prediction-asset", "prediction-extract"): "Index the column used in the filter.",
        },
        attachment_message_ids_by_id={
            ("reference-asset", "reference-extract"): {"m-user"},
            ("prediction-asset", "prediction-extract"): {"message-outside-episode"},
        },
    )
    assert result.evidence_locator_scores.true_positive == 0
    assert result.evidence_locator_scores.false_positive == 1
    assert result.evidence_locator_scores.false_negative == 1
    assert result.evidence_validity.rate == 0.0
    assert result.exact_span_validity.rate == 0.0


def test_unresolvable_experiment_evidence_is_reported_separately() -> None:
    prediction = _prediction_case([
        _prediction_record(
            "assertion:0001",
            "assertion",
            "The experiment showed a regression.",
            speaker_role="assistant",
            labels={"speech_act": "reported"},
            evidence=[EvidenceReference(
                source_type="experiment_result",
                experiment_run_id="experiment-run-1",
            )],
        )
    ])
    reference = _reference_case([
        ReferenceRecord(
            record_id="ref-assertion",
            record_type="assertion",
            content="The experiment showed a regression.",
            interpretation_class="explicit",
            speaker_role="assistant",
            labels={"speech_act": "reported"},
            evidence=[ReferenceEvidence(
                source_type="message",
                message_id="m-assistant",
                exact_span="Inspect the query plan before adding an index.",
            )],
        )
    ])
    result = evaluate_case(
        reference,
        prediction,
        _adjudication([("ref-assertion", "assertion:0001")]),
        message_text_by_id=MESSAGE_TEXT,
    )
    assert result.unverifiable_evidence_count == 1
    assert result.evidence_validity.rate is None


def test_prediction_normalizer_preserves_categories_and_is_deterministic() -> None:
    analysis = EpisodeAnalysisSubmission(
        episode_summary="The episode concerns database indexing.",
        intent_summary="Understand index selection.",
        topic_labels=["SQLite", "indexing"],
        interaction_observations=[InteractionObservation(
            event_type="question",
            actor_role="user",
            summary="The user asks how to index a table.",
            question_category="procedural",
            interpretation_class="explicit",
            source_message_ids=["m-user"],
        )],
        assertions=[SemanticAssertion(
            assertion_text="Inspect the query plan before adding an index.",
            speaker_role="assistant",
            speech_act="proposed",
            interpretation_class="explicit",
            evidence=[EvidenceReference(
                source_type="message",
                message_id="m-assistant",
                exact_span="Inspect the query plan before adding an index.",
            )],
        )],
        reasoning_observations=[ReasoningObservation(
            behaviour="verification",
            actor_role="assistant",
            observation="The assistant recommends checking the query plan.",
            interpretation_class="inferred",
            outcome_assessment="not_assessed",
            evidence=[EvidenceReference(source_type="message", message_id="m-assistant")],
        )],
        decisions=[DecisionObservation(
            decision_text="Inspect the query plan first.",
            decision_maker_role="user",
            state="proposed",
            evidence=[EvidenceReference(source_type="message", message_id="m-user")],
        )],
        knowledge_items=[KnowledgeCandidate(
            kind="procedure",
            scope="general",
            canonical_text="Inspect a SQLite query plan before adding an index.",
            interpretation_class="inferred",
            source_message_ids=["m-assistant"],
            exact_span="Inspect the query plan before adding an index.",
        )],
        open_questions=[OpenQuestionObservation(
            question_text="Which index is appropriate?",
            source_message_ids=["m-user"],
        )],
    )
    first = prediction_case_from_analysis(
        case_id="case-1",
        source_sha256=SOURCE_HASH,
        semantic_run_id="run-001",
        prompt_version="episode_semantic_prompt_v2",
        segmentation_version="user_turn_boundary_v1",
        model_label="fixture-model",
        analysis=analysis,
    )
    second = prediction_case_from_analysis(
        case_id="case-1",
        source_sha256=SOURCE_HASH,
        semantic_run_id="run-001",
        prompt_version="episode_semantic_prompt_v2",
        segmentation_version="user_turn_boundary_v1",
        model_label="fixture-model",
        analysis=analysis,
    )

    assert first.output_sha256 == second.output_sha256
    assert [item.prediction_id for item in first.records] == [
        item.prediction_id for item in second.records
    ]
    interaction = next(
        item for item in first.records if item.record_type == "interaction_observation"
    )
    assert interaction.labels == {
        "event_type": "question",
        "question_category": "procedural",
    }
    decision = next(item for item in first.records if item.record_type == "decision")
    assert decision.labels["decision_state"] == "proposed"
    knowledge = next(item for item in first.records if item.record_type == "knowledge_item")
    assert knowledge.quoted_span == "Inspect the query plan before adding an index."


def test_adjudication_rejects_duplicate_reference_and_prediction_matches() -> None:
    with pytest.raises(ValidationError, match="cannot be matched more than once"):
        CaseAdjudication(
            case_id="case-1",
            semantic_run_id="run-001",
            review_protocol_version="1.0",
            reviewer_ids=["reviewer-a", "reviewer-b"],
            review_complete=True,
            matches=[
                RecordMatch(
                    reference_record_id="ref-assertion",
                    prediction_id="assertion:0001",
                ),
                RecordMatch(
                    reference_record_id="ref-assertion",
                    prediction_id="assertion:0002",
                ),
            ],
        )


def test_adjudication_rejects_incomplete_review() -> None:
    with pytest.raises(ValidationError, match="must be marked complete"):
        CaseAdjudication(
            case_id="case-1",
            semantic_run_id="run-001",
            review_protocol_version="1.0",
            reviewer_ids=["reviewer-a", "reviewer-b"],
            review_complete=False,
            matches=[],
        )


def test_matching_rejects_a_cross_type_record_pair() -> None:
    with pytest.raises(ValueError, match="cannot cross record types"):
        evaluate_case(
            _reference_case(),
            _prediction_case(),
            _adjudication([("ref-assertion", "interaction_observation:0001")]),
            message_text_by_id=MESSAGE_TEXT,
        )


def test_matching_rejects_a_different_source_fingerprint() -> None:
    with pytest.raises(ValueError, match="source fingerprint"):
        evaluate_case(
            _reference_case(),
            _prediction_case(source_sha256="c" * 64),
            _adjudication(),
            message_text_by_id=MESSAGE_TEXT,
        )


def test_dataset_report_aggregates_counts_and_has_reproducible_identity() -> None:
    reference = _reference_case()
    prediction = _prediction_case()
    adjudication = _adjudication()
    dataset = EvaluationDataset(
        dataset_id="semantic-pilot",
        dataset_version="1.0.0",
        annotation_schema_version="1.2",
        created_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
        cases=[reference],
    )
    report = evaluate_dataset(
        dataset,
        [prediction],
        [adjudication],
        split="development",
        message_text_by_case={"case-1": MESSAGE_TEXT},
    )
    repeated = evaluate_dataset(
        dataset,
        [prediction],
        [adjudication],
        split="development",
        message_text_by_case={"case-1": MESSAGE_TEXT},
    )

    assert report.report_id == repeated.report_id
    assert report.case_count == 1
    assert report.overall.f1 == 1.0
    assert report.macro_f1 == 1.0
    assert report.semantic_run_ids == ["run-001"]
    assert report.pilot_category_scores["technical_problem_solving"].f1 == 1.0


def test_dataset_report_rejects_missing_prediction_or_adjudication() -> None:
    reference = _reference_case()
    dataset = EvaluationDataset(
        dataset_id="semantic-pilot",
        dataset_version="1.0.0",
        created_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
        cases=[reference],
    )
    with pytest.raises(ValueError, match="cover exactly"):
        evaluate_dataset(
            dataset,
            predictions=[],
            adjudications=[_adjudication()],
            split="development",
            message_text_by_case={"case-1": MESSAGE_TEXT},
        )



def test_dataset_reports_keep_development_and_holdout_separate() -> None:
    development_reference = _reference_case(case_id="case-development")
    holdout_reference = _reference_case(case_id="case-holdout").model_copy(update={
        "split": "holdout",
        "review_status": "adjudicated",
        "reviewer_ids": ["annotator-a", "annotator-b"],
    })
    dataset = EvaluationDataset(
        dataset_id="semantic-pilot",
        dataset_version="1.0.0",
        annotation_schema_version="1.2",
        created_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
        cases=[development_reference, holdout_reference],
    )
    development_prediction = _prediction_case(case_id="case-development")
    holdout_prediction = _prediction_case(
        case_id="case-holdout",
        semantic_run_id="run-holdout",
    )
    development_adjudication = _adjudication(case_id="case-development")
    holdout_adjudication = _adjudication(
        case_id="case-holdout",
        semantic_run_id="run-holdout",
    )

    development_report = evaluate_dataset(
        dataset,
        [development_prediction],
        [development_adjudication],
        split="development",
        message_text_by_case={"case-development": MESSAGE_TEXT},
    )
    holdout_report = evaluate_dataset(
        dataset,
        [holdout_prediction],
        [holdout_adjudication],
        split="holdout",
        message_text_by_case={"case-holdout": MESSAGE_TEXT},
    )

    assert development_report.split == "development"
    assert development_report.case_count == 1
    assert development_report.semantic_run_ids == ["run-001"]
    assert holdout_report.split == "holdout"
    assert holdout_report.case_count == 1
    assert holdout_report.semantic_run_ids == ["run-holdout"]
    assert development_report.report_id != holdout_report.report_id


def test_dataset_report_rejects_prediction_from_another_split() -> None:
    development_reference = _reference_case(case_id="case-development")
    holdout_reference = _reference_case(case_id="case-holdout").model_copy(update={
        "split": "holdout",
        "review_status": "adjudicated",
        "reviewer_ids": ["annotator-a", "annotator-b"],
    })
    dataset = EvaluationDataset(
        dataset_id="semantic-pilot",
        dataset_version="1.0.0",
        created_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
        cases=[development_reference, holdout_reference],
    )
    with pytest.raises(ValueError, match="cover exactly"):
        evaluate_dataset(
            dataset,
            [_prediction_case(case_id="case-holdout")],
            [_adjudication(case_id="case-holdout")],
            split="development",
            message_text_by_case={"case-development": MESSAGE_TEXT},
        )



def test_invalid_knowledge_quote_does_not_reduce_locator_validity() -> None:
    reference = _reference_case([
        ReferenceRecord(
            record_id="ref-knowledge",
            record_type="knowledge_item",
            content="Inspect a SQLite query plan before adding an index.",
            interpretation_class="inferred",
            labels={"kind": "procedure", "scope": "general"},
            evidence=[ReferenceEvidence(
                source_type="message",
                message_id="m-assistant",
                exact_span="Inspect the query plan before adding an index.",
            )],
        )
    ])
    prediction = _prediction_case([
        _prediction_record(
            "knowledge_item:0001",
            "knowledge_item",
            "Inspect a SQLite query plan before adding an index.",
            interpretation_class="inferred",
            labels={"kind": "procedure", "scope": "general"},
            evidence=[EvidenceReference(
                source_type="message",
                message_id="m-assistant",
            )],
            quoted_span="This quotation was not present in the source.",
        )
    ])
    result = evaluate_case(
        reference,
        prediction,
        _adjudication([("ref-knowledge", "knowledge_item:0001")]),
        message_text_by_id=MESSAGE_TEXT,
    )

    assert result.evidence_validity.rate == 1.0
    assert result.exact_span_validity.rate == 0.0



def test_evaluator_rejects_invalid_human_reference_evidence() -> None:
    reference = _reference_case([
        ReferenceRecord(
            record_id="ref-assertion",
            record_type="assertion",
            content="Inspect the query plan before adding an index.",
            interpretation_class="explicit",
            speaker_role="assistant",
            labels={"speech_act": "proposed"},
            evidence=[ReferenceEvidence(
                source_type="message",
                message_id="m-assistant",
                exact_span="This quotation was invented by the annotator.",
            )],
        )
    ])
    with pytest.raises(ValueError, match="Exact reference span is not present"):
        evaluate_case(
            reference,
            _prediction_case([
                _prediction_record(
                    "assertion:0001",
                    "assertion",
                    "Inspect the query plan before adding an index.",
                    speaker_role="assistant",
                    labels={"speech_act": "proposed"},
                    evidence=[EvidenceReference(
                        source_type="message",
                        message_id="m-assistant",
                    )],
                )
            ]),
            _adjudication([("ref-assertion", "assertion:0001")]),
            message_text_by_id=MESSAGE_TEXT,
        )
