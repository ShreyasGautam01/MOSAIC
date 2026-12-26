"""Versioned, source-grounded contracts for semantic episode analysis.

These models define the untrusted model-output boundary. They do not establish
that an assertion is factually true or that an observed strategy is effective.
The service layer must validate all references against the episode's source data.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator

from mosaic.schemas import KnowledgeCandidate, Role

InterpretationClass = Literal["explicit", "inferred"]
EvidenceStance = Literal["supports", "challenges", "qualifies", "context_only"]
InteractionType = Literal[
    "question", "request", "response", "clarification", "correction", "challenge",
    "acceptance", "rejection", "decision", "attempt", "result", "reflection", "other",
]
QuestionCategory = Literal[
    "factual", "conceptual", "procedural", "analytical", "comparative", "diagnostic",
    "evaluative", "exploratory", "metacognitive", "creative", "other",
]
SpeechAct = Literal[
    "asserted", "proposed", "assumed", "questioned", "denied", "conditional",
    "reported", "uncertain",
]
ReasoningBehaviour = Literal[
    "problem_decomposition", "objective_clarification", "constraint_identification",
    "alternative_generation", "comparison", "assumption_identification", "evidence_seeking",
    "causal_analysis", "abstraction", "generalisation", "counterexample_search",
    "verification", "correction", "synthesis", "revision", "other",
]
DecisionState = Literal[
    "proposed", "accepted_explicitly", "rejected_explicitly",
    "superseded_explicitly", "unresolved",
]


class SemanticModel(BaseModel):
    """Strict base for all model-produced semantic records."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EvidenceReference(SemanticModel):
    """A typed pointer to evidence; source payloads remain in canonical storage."""

    source_type: Literal["message", "attachment_text", "experiment_result"]
    stance: EvidenceStance = "context_only"
    message_id: str | None = Field(default=None, min_length=1, max_length=128)
    attachment_asset_id: str | None = Field(default=None, min_length=1, max_length=128)
    attachment_extraction_id: str | None = Field(default=None, min_length=1, max_length=128)
    experiment_run_id: str | None = Field(default=None, min_length=1, max_length=128)
    exact_span: str | None = Field(default=None, min_length=1, max_length=4_000)
    note: str = Field(default="", max_length=1_000)

    @model_validator(mode="after")
    def validate_typed_locator(self) -> EvidenceReference:
        if self.source_type == "message":
            valid = self.message_id is not None and all(
                value is None for value in (
                    self.attachment_asset_id,
                    self.attachment_extraction_id,
                    self.experiment_run_id,
                )
            )
        elif self.source_type == "attachment_text":
            valid = (
                self.attachment_asset_id is not None
                and self.attachment_extraction_id is not None
                and self.message_id is None
                and self.experiment_run_id is None
                and self.exact_span is not None
            )
        else:
            valid = (
                self.experiment_run_id is not None
                and self.message_id is None
                and self.attachment_asset_id is None
                and self.attachment_extraction_id is None
                and self.exact_span is None
            )
        if not valid:
            raise ValueError("Evidence locator fields do not match source_type")
        return self


class InteractionObservation(SemanticModel):
    """An observable interaction event, attributed to its actual speaker."""

    event_type: InteractionType
    actor_role: Role
    intent: str = Field(default="", max_length=500)
    summary: str = Field(min_length=1, max_length=2_000)
    question_category: QuestionCategory | None = None
    interpretation_class: InterpretationClass = "inferred"
    source_message_ids: list[str] = Field(min_length=1, max_length=30)

    @field_validator("source_message_ids")
    @classmethod
    def unique_source_message_ids(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("source_message_ids must be unique")
        return value

    @model_validator(mode="after")
    def question_category_requires_question_event(self) -> InteractionObservation:
        if self.question_category is not None and self.event_type not in {
            "question", "request", "clarification",
        }:
            raise ValueError("question_category is only valid for question, request, or clarification events")
        return self


class SemanticAssertion(SemanticModel):
    """A proposition attributed to a speaker; attribution is not truth validation."""

    assertion_text: str = Field(min_length=1, max_length=4_000)
    speaker_role: Role
    speech_act: SpeechAct
    interpretation_class: InterpretationClass = "explicit"
    evidence: list[EvidenceReference] = Field(min_length=1, max_length=20)


class ReasoningObservation(SemanticModel):
    """A source-grounded description of visible reasoning behaviour, not hidden CoT."""

    behaviour: ReasoningBehaviour
    actor_role: Role
    observation: str = Field(min_length=1, max_length=2_000)
    interpretation_class: InterpretationClass = "inferred"
    outcome_assessment: Literal[
        "effective_observed", "ineffective_observed", "mixed_or_contextual", "not_assessed",
    ] = "not_assessed"
    evidence: list[EvidenceReference] = Field(min_length=1, max_length=20)


class DecisionObservation(SemanticModel):
    """A decision candidate that preserves proposal, acceptance and rejection states."""

    decision_text: str = Field(min_length=1, max_length=2_000)
    decision_maker_role: Role
    state: DecisionState
    interpretation_class: InterpretationClass = "inferred"
    alternatives: list[str] = Field(default_factory=list, max_length=20)
    rationale: str = Field(default="", max_length=4_000)
    evidence: list[EvidenceReference] = Field(min_length=1, max_length=20)


class OpenQuestionObservation(SemanticModel):
    question_text: str = Field(min_length=1, max_length=2_000)
    interpretation_class: InterpretationClass = "inferred"
    source_message_ids: list[str] = Field(min_length=1, max_length=20)

    @field_validator("source_message_ids")
    @classmethod
    def unique_source_message_ids(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("source_message_ids must be unique")
        return value


class EpisodeAnalysisSubmission(SemanticModel):
    """Complete bounded analysis result for one episode; IDs are server-owned."""

    schema_version: Literal["1.0"] = "1.0"
    episode_summary: str = Field(min_length=1, max_length=8_000)
    intent_summary: str = Field(default="", max_length=2_000)
    topic_labels: list[str] = Field(default_factory=list, max_length=20)
    interaction_observations: list[InteractionObservation] = Field(default_factory=list, max_length=120)
    assertions: list[SemanticAssertion] = Field(default_factory=list, max_length=200)
    reasoning_observations: list[ReasoningObservation] = Field(default_factory=list, max_length=100)
    decisions: list[DecisionObservation] = Field(default_factory=list, max_length=80)
    knowledge_items: list[KnowledgeCandidate] = Field(default_factory=list, max_length=200)
    open_questions: list[OpenQuestionObservation] = Field(default_factory=list, max_length=80)
    limitations: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("knowledge_items")
    @classmethod
    def models_cannot_self_confirm_knowledge(
        cls, value: list[KnowledgeCandidate]
    ) -> list[KnowledgeCandidate]:
        if any(item.interpretation_class == "user_confirmed" for item in value):
            raise ValueError("Model output cannot mark knowledge as user_confirmed")
        return value


def _referenced_message_ids(analysis: EpisodeAnalysisSubmission) -> set[str]:
    references: set[str] = set()
    for observation in analysis.interaction_observations:
        references.update(observation.source_message_ids)
    for assertion in analysis.assertions:
        references.update(
            evidence.message_id for evidence in assertion.evidence
            if evidence.message_id is not None
        )
    for observation in analysis.reasoning_observations:
        references.update(
            evidence.message_id for evidence in observation.evidence
            if evidence.message_id is not None
        )
    for decision in analysis.decisions:
        references.update(
            evidence.message_id for evidence in decision.evidence
            if evidence.message_id is not None
        )
    for question in analysis.open_questions:
        references.update(question.source_message_ids)
    for item in analysis.knowledge_items:
        references.update(item.source_message_ids)
    return references


def _message_evidence_ids(evidence: Sequence[EvidenceReference]) -> set[str]:
    return {
        item.message_id
        for item in evidence
        if item.source_type == "message" and item.message_id is not None
    }


def _validate_actor_role(
    actor_role: str,
    message_ids: set[str],
    message_roles: Mapping[str, str],
    *,
    observation_type: str,
) -> None:
    if actor_role == "unknown":
        return
    if not message_ids:
        raise ValueError(
            f"{observation_type} actor role cannot be verified without message evidence"
        )
    source_roles = {message_roles[message_id] for message_id in message_ids}
    if source_roles != {actor_role}:
        raise ValueError(
            f"{observation_type} actor role '{actor_role}' does not match all cited source message roles"
        )


def validate_episode_evidence(
    analysis: EpisodeAnalysisSubmission,
    message_contents: Mapping[str, str],
    message_roles: Mapping[str, str] | None = None,
) -> None:
    """Reject fabricated message IDs and exact spans absent from cited messages.

    Attachment and experiment locators are structurally validated by
    EvidenceReference and must be checked against database records by the
    persistence service. Supply message_roles to validate speaker attribution.
    """

    available_ids = set(message_contents)
    referenced_ids = _referenced_message_ids(analysis)
    unknown_ids = sorted(referenced_ids - available_ids)
    if unknown_ids:
        raise ValueError(
            "Analysis referenced message IDs outside the episode: " + ", ".join(unknown_ids)
        )

    if message_roles is not None:
        if set(message_roles) != available_ids:
            raise ValueError("Message role map must describe exactly the supplied episode messages")
        for observation in analysis.interaction_observations:
            _validate_actor_role(
                observation.actor_role,
                set(observation.source_message_ids),
                message_roles,
                observation_type="Interaction observation",
            )
        for assertion in analysis.assertions:
            _validate_actor_role(
                assertion.speaker_role,
                _message_evidence_ids(assertion.evidence),
                message_roles,
                observation_type="Semantic assertion",
            )
        for observation in analysis.reasoning_observations:
            _validate_actor_role(
                observation.actor_role,
                _message_evidence_ids(observation.evidence),
                message_roles,
                observation_type="Reasoning observation",
            )
        for decision in analysis.decisions:
            _validate_actor_role(
                decision.decision_maker_role,
                _message_evidence_ids(decision.evidence),
                message_roles,
                observation_type="Decision observation",
            )

    evidence_groups: Sequence[Sequence[EvidenceReference]] = [
        *(assertion.evidence for assertion in analysis.assertions),
        *(observation.evidence for observation in analysis.reasoning_observations),
        *(decision.evidence for decision in analysis.decisions),
    ]
    for evidence_group in evidence_groups:
        for evidence in evidence_group:
            if (
                evidence.source_type == "message"
                and evidence.exact_span is not None
                and evidence.message_id is not None
                and evidence.exact_span not in message_contents[evidence.message_id]
            ):
                raise ValueError(
                    f"Exact evidence span is not present in message {evidence.message_id}"
                )

    for item in analysis.knowledge_items:
        if item.exact_span is not None and not any(
            item.exact_span in message_contents[message_id]
            for message_id in item.source_message_ids
        ):
            raise ValueError("Knowledge item exact_span is not present in any cited source message")
