"""Normalize persisted semantic episode outputs into evaluation predictions."""

from __future__ import annotations

import hashlib
import json

from mosaic.evaluation.contracts import (
    PredictionCase,
    PredictionRecord,
    ReferenceRecordType,
)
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
    stored_output_sha256: str | None = None,
) -> PredictionCase:
    """Normalize one saved EpisodeAnalysisSubmission without invoking inference.

    Record order is preserved within each semantic record category. IDs are stable for
    the same output and category order. Semantic equivalence is deliberately not inferred
    here; reviewers create RecordMatch decisions separately.
    """

    parsed = EpisodeAnalysisSubmission.model_validate(analysis)
    payload = parsed.model_dump(mode="json")
    canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    computed_output_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    output_sha256 = stored_output_sha256 or computed_output_sha256
    if len(output_sha256) != 64 or any(character not in "0123456789abcdef" for character in output_sha256):
        raise ValueError("Stored semantic output hash must be a lowercase SHA-256 digest")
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

    for interaction in parsed.interaction_observations:
        labels: dict[str, str] = {"event_type": interaction.event_type}
        if interaction.question_category is not None:
            labels["question_category"] = interaction.question_category
        add(
            "interaction_observation",
            interaction.summary,
            interaction.interpretation_class,
            speaker_role=interaction.actor_role,
            labels=labels,
            evidence=[
                EvidenceReference(source_type="message", message_id=message_id)
                for message_id in interaction.source_message_ids
            ],
        )

    for assertion in parsed.assertions:
        add(
            "assertion",
            assertion.assertion_text,
            assertion.interpretation_class,
            speaker_role=assertion.speaker_role,
            labels={"speech_act": assertion.speech_act},
            evidence=assertion.evidence,
        )

    for reasoning in parsed.reasoning_observations:
        add(
            "reasoning_observation",
            reasoning.observation,
            reasoning.interpretation_class,
            speaker_role=reasoning.actor_role,
            labels={
                "behaviour": reasoning.behaviour,
                "outcome_assessment": reasoning.outcome_assessment,
            },
            evidence=reasoning.evidence,
        )

    for decision in parsed.decisions:
        add(
            "decision",
            decision.decision_text,
            decision.interpretation_class,
            speaker_role=decision.decision_maker_role,
            labels={"decision_state": decision.state},
            evidence=decision.evidence,
        )

    for knowledge in parsed.knowledge_items:
        if knowledge.interpretation_class == "explicit":
            knowledge_interpretation: InterpretationClass = "explicit"
        elif knowledge.interpretation_class == "inferred":
            knowledge_interpretation = "inferred"
        else:
            raise ValueError("Knowledge predictions cannot be user-confirmed")
        add(
            "knowledge_item",
            knowledge.canonical_text,
            knowledge_interpretation,
            labels={"kind": knowledge.kind, "scope": knowledge.scope},
            evidence=[
                EvidenceReference(source_type="message", message_id=message_id)
                for message_id in knowledge.source_message_ids
            ],
            quoted_span=knowledge.exact_span,
        )

    for question in parsed.open_questions:
        add(
            "open_question",
            question.question_text,
            question.interpretation_class,
            evidence=[
                EvidenceReference(source_type="message", message_id=message_id)
                for message_id in question.source_message_ids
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
