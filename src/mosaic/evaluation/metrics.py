"""Deterministic metrics over human-adjudicated semantic record matches."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence

from pydantic import Field

from mosaic.evaluation.contracts import (
    CaseAdjudication,
    CaseAnnotation,
    DatasetSplit,
    PilotCategory,
    EvaluationContract,
    EvaluationDataset,
    PredictionCase,
    ReferenceEvidence,
    ReferenceRecord,
)
from mosaic.evaluation.matching import validate_case_adjudication
from mosaic.semantic.contracts import EvidenceReference
from mosaic.evaluation.contracts import validate_case_evidence


EVALUATOR_VERSION = "semantic-evaluation-v1"


class PrecisionRecallF1(EvaluationContract):
    """Micro or per-category record/citation counts and derived metrics."""

    true_positive: int = Field(ge=0)
    false_positive: int = Field(ge=0)
    false_negative: int = Field(ge=0)
    precision: float = Field(ge=0, le=1)
    recall: float = Field(ge=0, le=1)
    f1: float = Field(ge=0, le=1)


class RateMetric(EvaluationContract):
    """A measured rate with its denominator; empty denominators remain undefined."""

    correct: int = Field(ge=0)
    total: int = Field(ge=0)
    rate: float | None = Field(default=None, ge=0, le=1)


class CaseEvaluation(EvaluationContract):
    """Auditable result for one reference/prediction/adjudication triplet."""

    case_id: str
    semantic_run_id: str
    pilot_category: PilotCategory
    reference_record_count: int
    predicted_record_count: int
    record_type_scores: dict[str, PrecisionRecallF1]
    overall: PrecisionRecallF1
    interpretation_class_accuracy: RateMetric
    speaker_attribution_accuracy: RateMetric
    label_accuracy: dict[str, RateMetric]
    evidence_locator_scores: PrecisionRecallF1
    evidence_validity: RateMetric
    exact_span_validity: RateMetric
    unverifiable_evidence_count: int
    unmatched_reference_ids: list[str]
    unmatched_prediction_ids: list[str]


class EvaluationReport(EvaluationContract):
    """Immutable deterministic scorecard for one dataset and selected predictions."""

    report_id: str
    evaluator_version: str
    dataset_id: str
    dataset_version: str
    split: DatasetSplit
    pilot_category_scores: dict[str, PrecisionRecallF1]
    case_count: int
    reference_record_count: int
    predicted_record_count: int
    semantic_run_ids: list[str]
    record_type_scores: dict[str, PrecisionRecallF1]
    overall: PrecisionRecallF1
    macro_f1: float | None = Field(default=None, ge=0, le=1)
    interpretation_class_accuracy: RateMetric
    speaker_attribution_accuracy: RateMetric
    label_accuracy: dict[str, RateMetric]
    evidence_locator_scores: PrecisionRecallF1
    evidence_validity: RateMetric
    exact_span_validity: RateMetric
    unverifiable_evidence_count: int
    cases: list[CaseEvaluation]


def _prf(true_positive: int, false_positive: int, false_negative: int) -> PrecisionRecallF1:
    precision_denominator = true_positive + false_positive
    recall_denominator = true_positive + false_negative
    precision = true_positive / precision_denominator if precision_denominator else 0.0
    recall = true_positive / recall_denominator if recall_denominator else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return PrecisionRecallF1(
        true_positive=true_positive,
        false_positive=false_positive,
        false_negative=false_negative,
        precision=precision,
        recall=recall,
        f1=f1,
    )


def _rate(correct: int, total: int) -> RateMetric:
    return RateMetric(
        correct=correct,
        total=total,
        rate=(correct / total) if total else None,
    )


def _reference_labels(record: ReferenceRecord) -> dict[str, str]:
    labels = dict(record.labels)
    if record.decision_state is not None:
        labels["decision_state"] = record.decision_state
    return labels


def _evidence_key(evidence: EvidenceReference | ReferenceEvidence) -> tuple[str, ...]:
    if evidence.source_type == "message":
        return ("message", str(evidence.message_id))
    if evidence.source_type == "attachment_text":
        return (
            "attachment_text",
            str(evidence.attachment_asset_id),
            str(evidence.attachment_extraction_id),
        )
    return ("experiment_result", str(evidence.experiment_run_id))


def _prediction_evidence_validity(
    prediction: PredictionCase,
    message_text_by_id: Mapping[str, str],
    attachment_text_by_id: Mapping[tuple[str, str], str],
    attachment_message_ids_by_id: Mapping[tuple[str, str], set[str]],
) -> tuple[int, int, int, int, int]:
    """Return valid refs, invalid refs, unverifiable refs, valid spans, total spans."""

    valid = 0
    invalid = 0
    unverifiable = 0
    valid_spans = 0
    total_spans = 0
    episode_message_ids = set(message_text_by_id)

    for record in prediction.records:
        message_evidence_ids: set[str] = set()
        for evidence in record.evidence:
            if evidence.source_type == "message":
                message_id = evidence.message_id
                if message_id is None or message_id not in episode_message_ids:
                    invalid += 1
                    if evidence.exact_span is not None:
                        total_spans += 1
                    continue
                message_evidence_ids.add(message_id)
                valid += 1
                if evidence.exact_span is not None:
                    total_spans += 1
                    if evidence.exact_span in message_text_by_id[message_id]:
                        valid_spans += 1
            elif evidence.source_type == "attachment_text":
                asset_id = evidence.attachment_asset_id
                extraction_id = evidence.attachment_extraction_id
                if asset_id is None or extraction_id is None:
                    invalid += 1
                    if evidence.exact_span is not None:
                        total_spans += 1
                    continue
                key = (asset_id, extraction_id)
                source_text = attachment_text_by_id.get(key)
                linked_message_ids = attachment_message_ids_by_id.get(key, set())
                is_linked = bool(episode_message_ids.intersection(linked_message_ids))
                if source_text is None or not is_linked:
                    invalid += 1
                    if evidence.exact_span is not None:
                        total_spans += 1
                    continue
                valid += 1
                if evidence.exact_span is not None:
                    total_spans += 1
                    if evidence.exact_span in source_text:
                        valid_spans += 1
            else:
                # Experiment outputs need a separate, workspace-scoped evidence resolver.
                # Do not silently count those references as valid.
                unverifiable += 1

        if record.quoted_span is not None:
            total_spans += 1
            if any(
                record.quoted_span in message_text_by_id[message_id]
                for message_id in message_evidence_ids
            ):
                valid_spans += 1
 
    return valid, invalid, unverifiable, valid_spans, total_spans


def evaluate_case(
    reference_case: CaseAnnotation,
    prediction_case: PredictionCase,
    adjudication: CaseAdjudication,
    *,
    message_text_by_id: Mapping[str, str],
    attachment_text_by_id: Mapping[tuple[str, str], str] | None = None,
    attachment_message_ids_by_id: Mapping[tuple[str, str], set[str]] | None = None,
) -> CaseEvaluation:
    """Score one completely adjudicated episode without guessing semantic matches."""

    if set(message_text_by_id) != set(reference_case.episode_message_ids):
        raise ValueError(
            "Source message mapping must exactly match the selected episode's message IDs"
        )
    attachment_texts = attachment_text_by_id or {}
    attachment_links = attachment_message_ids_by_id or {}
    validate_case_evidence(
        reference_case,
        message_text_by_id,
        attachment_text_by_id=attachment_texts,
        attachment_message_ids_by_id=attachment_links,
    )
    matched = validate_case_adjudication(
        reference_case,
        prediction_case,
        adjudication,
    )
    reference_by_id = {record.record_id: record for record in reference_case.records}
    prediction_by_id = {
        record.prediction_id: record for record in prediction_case.records
    }
    matched_prediction_ids = {record.prediction_id for record in matched.values()}
    matched_reference_ids = set(matched)

    reference_counts = Counter(record.record_type for record in reference_case.records)
    prediction_counts = Counter(record.record_type for record in prediction_case.records)
    matched_counts = Counter(record.record_type for record in reference_case.records
                              if record.record_id in matched_reference_ids)
    record_types = sorted(set(reference_counts) | set(prediction_counts))
    record_type_scores: dict[str, PrecisionRecallF1] = {}
    for record_type in record_types:
        true_positive = matched_counts[record_type]
        record_type_scores[record_type] = _prf(
            true_positive,
            prediction_counts[record_type] - true_positive,
            reference_counts[record_type] - true_positive,
        )
    overall = _prf(
        sum(score.true_positive for score in record_type_scores.values()),
        sum(score.false_positive for score in record_type_scores.values()),
        sum(score.false_negative for score in record_type_scores.values()),
    )

    interpretation_correct = 0
    interpretation_total = 0
    attribution_correct = 0
    attribution_total = 0
    label_correct: Counter[str] = Counter()
    label_total: Counter[str] = Counter()
    evidence_true_positive = 0
    evidence_false_positive = 0
    evidence_false_negative = 0

    for reference_id, predicted in matched.items():
        reference = reference_by_id[reference_id]
        interpretation_total += 1
        if reference.interpretation_class == predicted.interpretation_class:
            interpretation_correct += 1

        if reference.speaker_role is not None:
            attribution_total += 1
            if reference.speaker_role == predicted.speaker_role:
                attribution_correct += 1

        expected_labels = _reference_labels(reference)
        for label_name, expected_value in expected_labels.items():
            label_total[label_name] += 1
            if predicted.labels.get(label_name) == expected_value:
                label_correct[label_name] += 1

        expected_evidence = Counter(_evidence_key(item) for item in reference.evidence)
        actual_evidence = Counter(_evidence_key(item) for item in predicted.evidence)
        common = expected_evidence & actual_evidence
        evidence_true_positive += sum(common.values())
        evidence_false_positive += sum((actual_evidence - expected_evidence).values())
        evidence_false_negative += sum((expected_evidence - actual_evidence).values())

    (
        valid_evidence,
        invalid_evidence,
        unverifiable_evidence,
        valid_spans,
        total_spans,
    ) = _prediction_evidence_validity(
        prediction_case,
        message_text_by_id,
        attachment_texts,
        attachment_links,
    )

    return CaseEvaluation(
        case_id=reference_case.case_id,
        semantic_run_id=prediction_case.semantic_run_id,
        pilot_category=reference_case.pilot_category,
        reference_record_count=len(reference_case.records),
        predicted_record_count=len(prediction_case.records),
        record_type_scores=record_type_scores,
        overall=overall,
        interpretation_class_accuracy=_rate(
            interpretation_correct, interpretation_total
        ),
        speaker_attribution_accuracy=_rate(attribution_correct, attribution_total),
        label_accuracy={
            label: _rate(label_correct[label], total)
            for label, total in sorted(label_total.items())
        },
        evidence_locator_scores=_prf(
            evidence_true_positive,
            evidence_false_positive,
            evidence_false_negative,
        ),
        evidence_validity=_rate(
            valid_evidence,
            valid_evidence + invalid_evidence,
        ),
        exact_span_validity=_rate(valid_spans, total_spans),
        unverifiable_evidence_count=unverifiable_evidence,
        unmatched_reference_ids=sorted(set(reference_by_id) - matched_reference_ids),
        unmatched_prediction_ids=sorted(set(prediction_by_id) - matched_prediction_ids),
    )


def _aggregate_prf(scores: Sequence[PrecisionRecallF1]) -> PrecisionRecallF1:
    return _prf(
        sum(score.true_positive for score in scores),
        sum(score.false_positive for score in scores),
        sum(score.false_negative for score in scores),
    )


def _aggregate_rates(scores: Sequence[RateMetric]) -> RateMetric:
    return _rate(
        sum(score.correct for score in scores),
        sum(score.total for score in scores),
    )


def evaluate_dataset(
    dataset: EvaluationDataset,
    predictions: Sequence[PredictionCase],
    adjudications: Sequence[CaseAdjudication],
    *,
    split: DatasetSplit,
    message_text_by_case: Mapping[str, Mapping[str, str]],
    attachment_text_by_case: Mapping[str, Mapping[tuple[str, str], str]] | None = None,
    attachment_message_ids_by_case: Mapping[
        str, Mapping[tuple[str, str], set[str]]
    ] | None = None,
) -> EvaluationReport:
    """Evaluate exactly one dataset split and return a reproducible scorecard.

    Development and holdout cases are never aggregated into the same report. Each
    selected case needs exactly one saved prediction and one complete adjudication.
    The caller supplies canonical source text already resolved from MOSAIC's local
    database. This function performs no file, database, network, or inference operations.
    """

    selected_cases = [case for case in dataset.cases if case.split == split]
    if not selected_cases:
        raise ValueError(f"The dataset contains no cases in the requested split: {split}")

    prediction_by_case = {prediction.case_id: prediction for prediction in predictions}
    adjudication_by_case = {item.case_id: item for item in adjudications}
    expected_case_ids = {case.case_id for case in selected_cases}
    if len(prediction_by_case) != len(predictions):
        raise ValueError("A dataset cannot contain more than one prediction per case")
    if len(adjudication_by_case) != len(adjudications):
        raise ValueError("A dataset cannot contain more than one adjudication per case")
    if set(prediction_by_case) != expected_case_ids:
        raise ValueError("Predictions must cover exactly the dataset's cases")
    if set(adjudication_by_case) != expected_case_ids:
        raise ValueError("Adjudications must cover exactly the dataset's cases")
    if set(message_text_by_case) != expected_case_ids:
        raise ValueError("Source messages must be supplied for exactly the dataset's cases")

    attachments = attachment_text_by_case or {}
    attachment_links = attachment_message_ids_by_case or {}
    if not set(attachments).issubset(expected_case_ids):
        raise ValueError("Attachment text supplied for a case outside the selected split")
    if not set(attachment_links).issubset(expected_case_ids):
        raise ValueError("Attachment links supplied for a case outside the selected split")
    case_scores: list[CaseEvaluation] = []
    for reference_case in selected_cases:
        case_id = reference_case.case_id
        case_scores.append(
            evaluate_case(
                reference_case,
                prediction_by_case[case_id],
                adjudication_by_case[case_id],
                message_text_by_id=message_text_by_case[case_id],
                attachment_text_by_id=attachments.get(case_id),
                attachment_message_ids_by_id=attachment_links.get(case_id),
            )
        )

    all_type_names = sorted({
        name
        for score in case_scores
        for name in score.record_type_scores
    })
    type_scores = {
        name: _aggregate_prf([
            score.record_type_scores[name]
            for score in case_scores
            if name in score.record_type_scores
        ])
        for name in all_type_names
    }
    overall = _aggregate_prf([score.overall for score in case_scores])
    category_groups: dict[PilotCategory, list[PrecisionRecallF1]] = defaultdict(list)
    for score in case_scores:
        category_groups[score.pilot_category].append(score.overall)
    pilot_category_scores = {
        category: _aggregate_prf(scores)
        for category, scores in sorted(category_groups.items())
    }
    active_f1 = [
        metric.f1 for metric in type_scores.values()
        if metric.true_positive + metric.false_positive + metric.false_negative > 0
    ]
    label_names = sorted({
        name for score in case_scores for name in score.label_accuracy
    })
    label_scores = {
        name: _aggregate_rates([
            score.label_accuracy[name]
            for score in case_scores
            if name in score.label_accuracy
        ])
        for name in label_names
    }
    locator_scores = _aggregate_prf([
        score.evidence_locator_scores for score in case_scores
    ])
    validity = _aggregate_rates([score.evidence_validity for score in case_scores])
    span_validity = _aggregate_rates([
        score.exact_span_validity for score in case_scores
    ])

    annotation_hashes = sorted(
        (
            case.case_id,
            hashlib.sha256(
                json.dumps(
                    case.model_dump(mode="json"),
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
        )
        for case in selected_cases
    )
    identity = {
        "evaluator_version": EVALUATOR_VERSION,
        "dataset_id": dataset.dataset_id,
        "dataset_version": dataset.dataset_version,
        "annotation_schema_version": dataset.annotation_schema_version,
        "split": split,
        "annotation_hashes": annotation_hashes,
        "predictions": sorted(
            (
                item.case_id,
                item.semantic_run_id,
                item.source_sha256,
                item.output_sha256,
                item.schema_version,
                item.prompt_version,
                item.segmentation_version,
                item.model_label,
                item.model_version,
            )
            for item in predictions
        ),
        "adjudications": sorted(
            (
                item.case_id,
                item.semantic_run_id,
                item.review_protocol_version,
                item.review_complete,
                tuple(sorted(item.reviewer_ids)),
                tuple(sorted(
                    (match.reference_record_id, match.prediction_id)
                    for match in item.matches
                )),
            )
            for item in adjudications
        ),
    }
    report_id = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return EvaluationReport(
        report_id=report_id,
        evaluator_version=EVALUATOR_VERSION,
        dataset_id=dataset.dataset_id,
        dataset_version=dataset.dataset_version,
        split=split,
        pilot_category_scores={
            str(category): score for category, score in pilot_category_scores.items()
        },
        case_count=len(case_scores),
        reference_record_count=sum(score.reference_record_count for score in case_scores),
        predicted_record_count=sum(score.predicted_record_count for score in case_scores),
        semantic_run_ids=sorted({score.semantic_run_id for score in case_scores}),
        record_type_scores=type_scores,
        overall=overall,
        macro_f1=(sum(active_f1) / len(active_f1)) if active_f1 else None,
        interpretation_class_accuracy=_aggregate_rates([
            score.interpretation_class_accuracy for score in case_scores
        ]),
        speaker_attribution_accuracy=_aggregate_rates([
            score.speaker_attribution_accuracy for score in case_scores
        ]),
        label_accuracy=label_scores,
        evidence_locator_scores=locator_scores,
        evidence_validity=validity,
        exact_span_validity=span_validity,
        unverifiable_evidence_count=sum(
            score.unverifiable_evidence_count for score in case_scores
        ),
        cases=case_scores,
    )
