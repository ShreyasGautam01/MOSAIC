"""Validate explicit human adjudications before computing semantic quality metrics."""

from __future__ import annotations

from mosaic.evaluation.contracts import (
    CaseAdjudication,
    CaseAnnotation,
    PredictionCase,
    PredictionRecord,
)


def validate_case_adjudication(
    reference_case: CaseAnnotation,
    prediction_case: PredictionCase,
    adjudication: CaseAdjudication,
) -> dict[str, PredictionRecord]:
    """Validate a complete, two-reviewer equivalence map for one saved prediction.

    A match means reviewers agree that the prediction expresses the same underlying
    semantic item as the reference. It does not mean that attribution, interpretation
    class, labels, or evidence are correct; those dimensions are scored independently.
    Unmatched references become false negatives and unmatched predictions become false
    positives. No text-similarity or LLM-based matching is performed.
    """

    if prediction_case.case_id != reference_case.case_id:
        raise ValueError("Prediction case does not match the reference annotation")
    if prediction_case.source_sha256 != reference_case.source_sha256:
        raise ValueError("Prediction source fingerprint does not match the reference case")
    if adjudication.case_id != reference_case.case_id:
        raise ValueError("Adjudication case does not match the reference annotation")
    if adjudication.semantic_run_id != prediction_case.semantic_run_id:
        raise ValueError("Adjudication semantic run does not match the prediction")
    if not adjudication.review_complete:
        raise ValueError("Record matching must be marked complete before scoring")

    reference_by_id = {record.record_id: record for record in reference_case.records}
    prediction_by_id = {
        record.prediction_id: record for record in prediction_case.records
    }
    matched_predictions: dict[str, PredictionRecord] = {}

    for match in adjudication.matches:
        reference = reference_by_id.get(match.reference_record_id)
        if reference is None:
            raise ValueError(
                f"Adjudication references an unknown reference record: {match.reference_record_id}"
            )
        prediction = prediction_by_id.get(match.prediction_id)
        if prediction is None:
            raise ValueError(
                f"Adjudication references an unknown prediction: {match.prediction_id}"
            )
        if reference.record_type != prediction.record_type:
            raise ValueError(
                "A semantic-equivalence match cannot cross record types: "
                f"{reference.record_type} != {prediction.record_type}"
            )
        matched_predictions[reference.record_id] = prediction

    return matched_predictions
