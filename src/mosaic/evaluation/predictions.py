"""Normalize persisted semantic episode outputs into evaluation predictions."""

from __future__ import annotations

import hashlib
import json

from mosaic.evaluation.contracts import PredictionCase, PredictionRecord, ReferenceRecordType
from mosaic.schemas import Role
from mosaic.semantic.contracts import (
    EpisodeAnalysisSubmission,
    EvidenceReference,
    InterpretationClass,
)


def _stable_record_id(record_type: ReferenceRecordType, ordinal: int) -> str:
    """Return a deterministic ID scoped to one normalized prediction."""

    return f"{record_type}:{ordinal:04d}"


def prediction_case_from_analysis(
    *,
    case_id: str,
    source_sha256: str,
    semantic_run_id: str,
    prompt_version: str,
    segmentation_version: str,
    model_label: str,
    analysis: EpisodeAnalysisSubmission | dict[str, object],
    model_version: str = "unknown",
) -> PredictionCase:
    """Normalize one saved EpisodeAnalysisSubmission without invoking inference.

    Record order is preserved within each semantic record category. IDs are stable for
    the same output and category order. Semantic equivalence is deliberately not inferred
    here; reviewers create RecordMatch decisions separately.
    """

    parsed = EpisodeAnalysisSubmission.model_validate(analysis)
    payload = parsed.model_dump(mode="json")
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    output_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    records: list[PredictionRecord] = []
    counters: dict[str, int] = {}

    def add(
        record_type: ReferenceRecordType,
        content: str,
        interpretation_class: InterpretationClass,
        *,
        speaker_role: Role | None = None,
        labels: dict[str, str] | None = None,
        evidence: list[EvidenceReference] | None = None,
        quoted_span: str | None = None,
    ) -> None:
        if not content.strip():
            return
        ordinal = counters.get(record_type, 0) + 1
        counters[record_type] = ordinal
        records.append(
            PredictionRecord(
                prediction_id=_stable_record_id(record_type, ordinal),
                record_type=record_type,
                content=content,
                interpretation_class=interpretation_class,
                speaker_role=speaker_role,
                labels=labels or {},
                evidence=evidence or [],
                quoted_span=quoted_span,
            )
        )

    add("episode_summary", parsed.episode_summary, "inferred")
    if parsed.intent_summary:
        add("intent_summary", parsed.intent_summary, "inferred")
    for topic in parsed.topic_labels:
        add("topic_label", topic, "inferred", labels={"topic": topic})

    for item in parsed.interaction_observations:
        labels = {"event_type": item.event_type}
        if item.question_category is not None:
            labels["question_category"] = item.question_category
        add(
            "interaction_observation",
            item.summary,
            item.interpretation_class,
            speaker_role=item.actor_role,
            labels=labels,
            evidence=[
                EvidenceReference(source_type="message", message_id=message_id)
                for message_id in item.source_message_ids
            ],
        )

    for item in parsed.assertions:
        add(
            "assertion",
            item.assertion_text,
            item.interpretation_class,
            speaker_role=item.speaker_role,
            labels={"speech_act": item.speech_act},
            evidence=item.evidence,
        )

    for item in parsed.reasoning_observations:
        add(
            "reasoning_observation",
            item.observation,
            item.interpretation_class,
            speaker_role=item.actor_role,
            labels={
                "behaviour": item.behaviour,
                "outcome_assessment": item.outcome_assessment,
            },
            evidence=item.evidence,
        )

    for item in parsed.decisions:
        add(
            "decision",
            item.decision_text,
            item.interpretation_class,
            speaker_role=item.decision_maker_role,
            labels={"decision_state": item.state},
            evidence=item.evidence,
        )

    for item in parsed.knowledge_items:
        add(
            "knowledge_item",
            item.canonical_text,
            item.interpretation_class,
            labels={"kind": item.kind, "scope": item.scope},
            evidence=[
                EvidenceReference(source_type="message", message_id=message_id)
                for message_id in item.source_message_ids
            ],
            quoted_span=item.exact_span,
        )

    for item in parsed.open_questions:
        add(
            "open_question",
            item.question_text,
            item.interpretation_class,
            evidence=[
                EvidenceReference(source_type="message", message_id=message_id)
                for message_id in item.source_message_ids
            ],
        )

    return PredictionCase(
        case_id=case_id,
        source_sha256=source_sha256,
        semantic_run_id=semantic_run_id,
        output_sha256=output_sha256,
        schema_version=parsed.schema_version,
        prompt_version=prompt_version,
        segmentation_version=segmentation_version,
        model_label=model_label or "unknown",
        model_version=model_version or "unknown",
        records=records,
    )
