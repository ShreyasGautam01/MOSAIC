"""Strict, versioned contracts for human-reviewed semantic reference data."""

from __future__ import annotations

from collections.abc import Mapping, Set
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mosaic.schemas import Role
from mosaic.semantic.contracts import EvidenceReference

DatasetSplit = Literal["development", "holdout"]
ReviewStatus = Literal["draft", "reviewed", "adjudicated"]
PilotCategory = Literal[
    "technical_problem_solving",
    "conceptual_learning",
    "research",
    "debugging",
    "planning",
    "everyday_conversation",
]
InterpretationClass = Literal["explicit", "inferred"]
RecordImportance = Literal["critical", "important", "supplementary"]
ReferenceRecordType = Literal[
    "episode_summary",
    "intent_summary",
    "topic_label",
    "interaction_observation",
    "assertion",
    "reasoning_observation",
    "decision",
    "knowledge_item",
    "open_question",
]
DecisionState = Literal[
    "proposed",
    "accepted_explicitly",
    "rejected_explicitly",
    "superseded_explicitly",
    "unresolved",
]


class EvaluationContract(BaseModel):
    """Base contract: reject unknown fields and trim surrounding whitespace."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ReferenceEvidence(EvaluationContract):
    """A typed, exact source locator for one human reference record."""

    source_type: Literal["message", "attachment_text"]
    exact_span: str = Field(min_length=1, max_length=4_000)
    message_id: str | None = Field(default=None, min_length=1, max_length=128)
    attachment_asset_id: str | None = Field(default=None, min_length=1, max_length=128)
    attachment_extraction_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_typed_locator(self) -> ReferenceEvidence:
        if self.source_type == "message":
            valid = (
                self.message_id is not None
                and self.attachment_asset_id is None
                and self.attachment_extraction_id is None
            )
        else:
            valid = (
                self.message_id is None
                and self.attachment_asset_id is not None
                and self.attachment_extraction_id is not None
            )
        if not valid:
            raise ValueError("Evidence locator fields do not match source_type")
        return self


class ReferenceRecord(EvaluationContract):
    """A source-grounded human reference record, not an assertion of external truth."""

    record_id: str = Field(min_length=1, max_length=128)
    record_type: ReferenceRecordType
    content: str = Field(min_length=1, max_length=8_000)
    interpretation_class: InterpretationClass
    speaker_role: Role | None = None
    labels: dict[str, str] = Field(default_factory=dict, max_length=20)
    decision_state: DecisionState | None = None
    importance: RecordImportance = "important"
    evidence: list[ReferenceEvidence] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_record_semantics(self) -> ReferenceRecord:
        speaker_attributed_types = {
            "interaction_observation",
            "assertion",
            "reasoning_observation",
            "decision",
        }
        if self.record_type in speaker_attributed_types and self.speaker_role is None:
            raise ValueError(
                f"{self.record_type} reference records require speaker_role; use 'unknown' "
                "when the source does not establish attribution"
            )
        if any(not key.strip() or not value.strip() for key, value in self.labels.items()):
            raise ValueError("Reference record label keys and values cannot be blank")
        required_labels = {
            "interaction_observation": {"event_type"},
            "assertion": {"speech_act"},
            "reasoning_observation": {"behaviour", "outcome_assessment"},
            "knowledge_item": {"kind", "scope"},
        }.get(self.record_type, set())
        missing_labels = required_labels - set(self.labels)
        if missing_labels:
            raise ValueError(
                f"{self.record_type} reference records are missing required labels: "
                + ", ".join(sorted(missing_labels))
            )
        if self.record_type == "decision" and self.decision_state is None:
            raise ValueError("Decision reference records require decision_state")
        if self.record_type != "decision" and self.decision_state is not None:
            raise ValueError("decision_state is only valid for decision reference records")
        return self


class EvaluationCaseSelection(EvaluationContract):
    """A user-selected conversation episode to include in a private pilot dataset."""

    case_id: str = Field(min_length=1, max_length=128)
    conversation_id: str = Field(min_length=1, max_length=128)
    episode_no: int = Field(ge=1)
    split: DatasetSplit
    pilot_category: PilotCategory


class EvaluationSelection(EvaluationContract):
    """Bounded, versioned selection manifest used to scaffold an annotation dataset."""

    selection_schema_version: Literal["1.0"] = "1.0"
    dataset_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    dataset_version: str = Field(min_length=1, max_length=32)
    cases: list[EvaluationCaseSelection] = Field(min_length=1, max_length=5_000)

    @model_validator(mode="after")
    def validate_selection_integrity(self) -> EvaluationSelection:
        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("case_id values must be unique within a selection")
        split_by_conversation: dict[str, DatasetSplit] = {}
        for case in self.cases:
            previous = split_by_conversation.setdefault(case.conversation_id, case.split)
            if previous != case.split:
                raise ValueError(
                    "A conversation cannot appear in more than one dataset split: "
                    f"{case.conversation_id}"
                )
        return self


class CaseAnnotation(EvaluationContract):
    """Human annotation for one episode of one canonical conversation."""

    case_id: str = Field(min_length=1, max_length=128)
    conversation_id: str = Field(min_length=1, max_length=128)
    episode_no: int = Field(ge=1)
    episode_message_ids: list[str] = Field(min_length=1, max_length=80)
    split: DatasetSplit
    pilot_category: PilotCategory
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    review_status: ReviewStatus = "draft"
    reviewer_ids: list[str] = Field(default_factory=list, max_length=5)
    records: list[ReferenceRecord] = Field(default_factory=list, max_length=1_000)

    @field_validator("episode_message_ids", "reviewer_ids")
    @classmethod
    def validate_identifier_lists(cls, value: list[str]) -> list[str]:
        if any(not item for item in value):
            raise ValueError("identifier lists cannot contain blank values")
        return value

    @field_validator("episode_message_ids")
    @classmethod
    def unique_episode_message_ids(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("episode_message_ids must be unique")
        return value

    @model_validator(mode="after")
    def validate_review_state(self) -> CaseAnnotation:
        if len(self.reviewer_ids) != len(set(self.reviewer_ids)):
            raise ValueError("reviewer_ids must be unique")
        if self.review_status in {"reviewed", "adjudicated"} and not self.reviewer_ids:
            raise ValueError("reviewed cases require at least one reviewer")
        if self.review_status == "adjudicated" and len(self.reviewer_ids) < 2:
            raise ValueError("adjudicated cases require at least two distinct reviewers")
        record_ids = [record.record_id for record in self.records]
        if len(record_ids) != len(set(record_ids)):
            raise ValueError("record_id values must be unique within a case")
        return self


class PredictionRecord(EvaluationContract):
    """One normalized semantic output record with a stable ID within a prediction."""

    prediction_id: str = Field(min_length=1, max_length=128)
    record_type: ReferenceRecordType
    content: str = Field(min_length=1, max_length=8_000)
    interpretation_class: InterpretationClass
    speaker_role: Role | None = None
    labels: dict[str, str] = Field(default_factory=dict, max_length=20)
    evidence: list[EvidenceReference] = Field(default_factory=list, max_length=20)
    quoted_span: str | None = Field(default=None, min_length=1, max_length=4_000)

    @model_validator(mode="after")
    def validate_prediction_labels(self) -> PredictionRecord:
        if any(not key.strip() or not value.strip() for key, value in self.labels.items()):
            raise ValueError("Prediction record label keys and values cannot be blank")
        return self


class PredictionCase(EvaluationContract):
    """Saved semantic output normalized for one annotated episode."""

    case_id: str = Field(min_length=1, max_length=128)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_run_id: str = Field(min_length=1, max_length=128)
    output_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_version: str = Field(min_length=1, max_length=32)
    prompt_version: str = Field(min_length=1, max_length=64)
    segmentation_version: str = Field(min_length=1, max_length=64)
    model_label: str = Field(min_length=1, max_length=120)
    model_version: str = Field(default="unknown", max_length=120)
    records: list[PredictionRecord] = Field(default_factory=list, max_length=1_000)

    @model_validator(mode="after")
    def validate_prediction_ids(self) -> PredictionCase:
        identifiers = [record.prediction_id for record in self.records]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("prediction_id values must be unique within a prediction")
        return self


class RecordMatch(EvaluationContract):
    """A human-adjudicated semantic-equivalence link between one reference and prediction."""

    reference_record_id: str = Field(min_length=1, max_length=128)
    prediction_id: str = Field(min_length=1, max_length=128)


class CaseAdjudication(EvaluationContract):
    """Exhaustive human review of record equivalence for one episode and saved run."""

    case_id: str = Field(min_length=1, max_length=128)
    semantic_run_id: str = Field(min_length=1, max_length=128)
    review_protocol_version: str = Field(min_length=1, max_length=32)
    reviewer_ids: list[str] = Field(min_length=2, max_length=5)
    review_complete: bool
    matches: list[RecordMatch] = Field(default_factory=list, max_length=1_000)

    @model_validator(mode="after")
    def validate_adjudication_state(self) -> CaseAdjudication:
        if len(self.reviewer_ids) != len(set(self.reviewer_ids)):
            raise ValueError("adjudication reviewer_ids must be unique")
        if any(not reviewer_id.strip() for reviewer_id in self.reviewer_ids):
            raise ValueError("adjudication reviewer_ids cannot be blank")
        if not self.review_complete:
            raise ValueError("Record matching must be marked complete before scoring")
        reference_ids = [match.reference_record_id for match in self.matches]
        prediction_ids = [match.prediction_id for match in self.matches]
        if len(reference_ids) != len(set(reference_ids)):
            raise ValueError("A reference record cannot be matched more than once")
        if len(prediction_ids) != len(set(prediction_ids)):
            raise ValueError("A prediction cannot be matched more than once")
        return self


class EvaluationDataset(EvaluationContract):
    """A conversation-split, versioned set of human-reviewed reference cases."""

    dataset_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    dataset_version: str = Field(min_length=1, max_length=32)
    annotation_schema_version: Literal["1.2"] = "1.2"
    created_at: datetime
    cases: list[CaseAnnotation] = Field(min_length=1, max_length=5_000)

    @model_validator(mode="after")
    def validate_dataset_integrity(self) -> EvaluationDataset:
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must include a timezone")

        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("case_id values must be unique within a dataset")

        split_by_conversation: dict[str, DatasetSplit] = {}
        source_by_conversation: dict[str, str] = {}
        for case in self.cases:
            prior_split = split_by_conversation.setdefault(case.conversation_id, case.split)
            if prior_split != case.split:
                raise ValueError(
                    "A conversation cannot appear in more than one dataset split: "
                    f"{case.conversation_id}"
                )
            prior_source = source_by_conversation.setdefault(
                case.conversation_id, case.source_sha256
            )
            if prior_source != case.source_sha256:
                raise ValueError(
                    "All cases from one conversation must use the same source fingerprint: "
                    f"{case.conversation_id}"
                )
            if case.split == "holdout" and case.review_status != "adjudicated":
                raise ValueError("Holdout cases must be adjudicated before evaluation")

        return self


def validate_case_evidence(
    case: CaseAnnotation,
    message_text_by_id: Mapping[str, str],
    *,
    attachment_text_by_id: Mapping[tuple[str, str], str] | None = None,
    attachment_message_ids_by_id: Mapping[tuple[str, str], Set[str]] | None = None,
) -> None:
    """Validate reference evidence against exactly the selected episode's source data.

    The message mapping must contain only messages from the selected episode. Attachment
    evidence is accepted only when its extraction is present and at least one linked
    message belongs to that episode. Source text is never included in exception messages.
    """

    attachment_texts = attachment_text_by_id or {}
    attachment_links = attachment_message_ids_by_id or {}
    episode_message_ids = set(case.episode_message_ids)
    if set(message_text_by_id) != episode_message_ids:
        raise ValueError(
            "Source message mapping must exactly match the selected episode's message IDs"
        )

    for record in case.records:
        for evidence in record.evidence:
            if evidence.source_type == "message":
                message_id = evidence.message_id
                if message_id is None or message_id not in message_text_by_id:
                    raise ValueError(
                        f"Reference evidence points outside the selected episode: {message_id}"
                    )
                source_text = message_text_by_id[message_id]
                if evidence.exact_span not in source_text:
                    raise ValueError(
                        f"Exact reference span is not present in message {message_id}"
                    )
                continue

            asset_id = evidence.attachment_asset_id
            extraction_id = evidence.attachment_extraction_id
            if asset_id is None or extraction_id is None:
                raise ValueError("Attachment reference is missing its typed locator")
            attachment_id = (asset_id, extraction_id)
            if attachment_id not in attachment_texts:
                raise ValueError("Attachment reference does not resolve to an available extraction")
            linked_message_ids = attachment_links.get(attachment_id)
            if not linked_message_ids or not episode_message_ids.intersection(linked_message_ids):
                raise ValueError(
                    "Attachment reference is not linked to a message in the selected episode"
                )
            if evidence.exact_span not in attachment_texts[attachment_id]:
                raise ValueError("Exact reference span is not present in the attachment extraction")
