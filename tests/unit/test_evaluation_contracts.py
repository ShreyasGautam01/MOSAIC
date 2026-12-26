from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from mosaic.evaluation.annotations import (
    MAX_DATASET_MANIFEST_BYTES,
    EvaluationDatasetLoadError,
    load_dataset_manifest,
)
from mosaic.evaluation.contracts import (
    CaseAnnotation,
    EvaluationCaseSelection,
    EvaluationDataset,
    ReferenceEvidence,
    ReferenceRecord,
    validate_case_evidence,
)

FIXTURE_PATH = (
    Path(__file__).parents[1]
    / "fixtures"
    / "semantic_evaluation_dataset.json"
)

MESSAGE_TEXT = {
    "message-user": "How should I index a SQLite table?",
    "message-assistant": "Inspect the query plan before adding an index.",
}


def _record(**overrides: object) -> ReferenceRecord:
    values: dict[str, object] = {
        "record_id": "reference-1",
        "record_type": "assertion",
        "content": "Inspect the query plan before adding an index.",
        "interpretation_class": "explicit",
        "speaker_role": "assistant",
        "labels": {"speech_act": "proposed"},
        "evidence": [
            {
                "source_type": "message",
                "message_id": "message-assistant",
                "exact_span": "Inspect the query plan before adding an index.",
            }
        ],
    }
    values.update(overrides)
    return ReferenceRecord.model_validate(values)


def _case(**overrides: object) -> CaseAnnotation:
    values: dict[str, object] = {
        "case_id": "case-1",
        "conversation_id": "conversation-1",
        "episode_no": 1,
        "episode_message_ids": ["message-user", "message-assistant"],
        "split": "development",
        "pilot_category": "technical_problem_solving",
        "source_sha256": "a" * 64,
        "review_status": "reviewed",
        "reviewer_ids": ["reviewer-1"],
        "records": [_record()],
    }
    values.update(overrides)
    return CaseAnnotation.model_validate(values)


def _dataset(cases: list[CaseAnnotation] | None = None) -> EvaluationDataset:
    return EvaluationDataset(
        dataset_id="semantic-pilot",
        dataset_version="1.0.0",
        created_at=datetime.fromisoformat("2026-12-26T12:00:00+00:00"),
        cases=cases if cases is not None else [_case()],
    )


def test_synthetic_dataset_fixture_loads_and_validates_source_evidence() -> None:
    dataset = load_dataset_manifest(FIXTURE_PATH)
    assert dataset.dataset_id == "synthetic-semantic-pilot"
    assert len(dataset.cases) == 1
    validate_case_evidence(dataset.cases[0], {
        "synthetic-message-01": "How should I index a SQLite table?",
        "synthetic-message-02": "Inspect the query plan before adding an index.",
    })


def test_reference_evidence_requires_a_message_locator() -> None:
    with pytest.raises(ValidationError, match="Evidence locator fields do not match source_type"):
        ReferenceEvidence(
            source_type="message",
            exact_span="A quoted span.",
            attachment_asset_id="asset-1",
        )


def test_attachment_evidence_requires_asset_and_extraction_ids() -> None:
    with pytest.raises(ValidationError, match="Evidence locator fields do not match source_type"):
        ReferenceEvidence(
            source_type="attachment_text",
            exact_span="A quoted span.",
            attachment_asset_id="asset-1",
        )


def test_reference_record_requires_speaker_attribution_for_assertions() -> None:
    with pytest.raises(ValidationError, match="require speaker_role"):
        _record(speaker_role=None)


def test_unknown_role_is_valid_when_source_does_not_establish_attribution() -> None:
    record = _record(speaker_role="unknown")
    assert record.speaker_role == "unknown"


def test_decision_reference_requires_a_decision_state() -> None:
    with pytest.raises(ValidationError, match="require decision_state"):
        _record(record_type="decision", decision_state=None)


def test_decision_state_is_rejected_for_non_decision_record() -> None:
    with pytest.raises(ValidationError, match="only valid for decision"):
        _record(decision_state="accepted_explicitly")


def test_case_rejects_duplicate_record_ids() -> None:
    with pytest.raises(ValidationError, match="record_id values must be unique"):
        _case(records=[_record(), _record()])


def test_dataset_rejects_duplicate_case_ids() -> None:
    with pytest.raises(ValidationError, match="case_id values must be unique"):
        _dataset([_case(), _case(conversation_id="conversation-2")])


def test_dataset_rejects_one_conversation_in_multiple_splits() -> None:
    with pytest.raises(ValidationError, match="cannot appear in more than one dataset split"):
        _dataset([
            _case(case_id="dev-1", split="development"),
            _case(case_id="holdout-1", split="holdout", review_status="adjudicated",
                  reviewer_ids=["reviewer-1", "reviewer-2"]),
        ])


def test_dataset_rejects_inconsistent_source_hash_for_one_conversation() -> None:
    with pytest.raises(ValidationError, match="same source fingerprint"):
        _dataset([
            _case(case_id="case-1", episode_no=1),
            _case(case_id="case-2", episode_no=2, source_sha256="b" * 64),
        ])


def test_holdout_requires_adjudicated_reference_annotations() -> None:
    with pytest.raises(ValidationError, match="Holdout cases must be adjudicated"):
        _dataset([_case(split="holdout")])


def test_adjudicated_case_requires_two_distinct_reviewers() -> None:
    with pytest.raises(ValidationError, match="at least two distinct reviewers"):
        _case(review_status="adjudicated", reviewer_ids=["reviewer-1"])


def test_selection_manifest_rejects_duplicate_case_ids() -> None:
    from mosaic.evaluation.contracts import EvaluationSelection

    with pytest.raises(ValidationError, match="case_id values must be unique"):
        EvaluationSelection(
            dataset_id="semantic-pilot",
            dataset_version="1.0.0",
            cases=[
                EvaluationCaseSelection(
                    case_id="case-1",
                    conversation_id="conversation-1",
                    episode_no=1,
                    split="development",
                    pilot_category="debugging",
                ),
                EvaluationCaseSelection(
                    case_id="case-1",
                    conversation_id="conversation-2",
                    episode_no=1,
                    split="development",
                    pilot_category="research",
                ),
            ],
        )


def test_selection_manifest_rejects_conversation_split_leakage() -> None:
    from mosaic.evaluation.contracts import EvaluationSelection

    with pytest.raises(ValidationError, match="cannot appear in more than one dataset split"):
        EvaluationSelection(
            dataset_id="semantic-pilot",
            dataset_version="1.0.0",
            cases=[
                EvaluationCaseSelection(
                    case_id="case-dev",
                    conversation_id="conversation-1",
                    episode_no=1,
                    split="development",
                    pilot_category="debugging",
                ),
                EvaluationCaseSelection(
                    case_id="case-holdout",
                    conversation_id="conversation-1",
                    episode_no=2,
                    split="holdout",
                    pilot_category="debugging",
                ),
            ],
        )


def test_dataset_creation_timestamp_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError, match="must include a timezone"):
        EvaluationDataset(
            dataset_id="semantic-pilot",
            dataset_version="1.0.0",
            created_at=datetime.fromisoformat("2026-12-26T12:00:00"),
            cases=[_case()],
        )


def test_message_evidence_must_resolve_within_selected_episode() -> None:
    case = _case(episode_message_ids=["message-user"])
    with pytest.raises(ValueError, match="outside the selected episode"):
        validate_case_evidence(case, {"message-user": MESSAGE_TEXT["message-user"]})


def test_source_message_mapping_must_match_exact_episode_membership() -> None:
    case = _case(episode_message_ids=["message-user"])
    with pytest.raises(ValueError, match="exactly match the selected episode"):
        validate_case_evidence(case, MESSAGE_TEXT)


def test_episode_message_ids_must_be_unique() -> None:
    with pytest.raises(ValidationError, match="episode_message_ids must be unique"):
        _case(episode_message_ids=["message-user", "message-user"])


def test_message_evidence_requires_an_exact_source_span() -> None:
    with pytest.raises(ValueError, match="Exact reference span is not present"):
        validate_case_evidence(
            _case(),
            {
                "message-user": MESSAGE_TEXT["message-user"],
                "message-assistant": "The source says something different.",
            },
        )


def test_attachment_evidence_requires_an_available_extraction() -> None:
    case = _case(records=[_record(evidence=[{
        "source_type": "attachment_text",
        "attachment_asset_id": "asset-1",
        "attachment_extraction_id": "extraction-1",
        "exact_span": "Index the column used in the filter.",
    }])])
    with pytest.raises(ValueError, match="does not resolve"):
        validate_case_evidence(case, MESSAGE_TEXT)


def test_attachment_evidence_requires_a_link_to_the_selected_episode() -> None:
    case = _case(records=[_record(evidence=[{
        "source_type": "attachment_text",
        "attachment_asset_id": "asset-1",
        "attachment_extraction_id": "extraction-1",
        "exact_span": "Index the column used in the filter.",
    }])])
    attachment_id = ("asset-1", "extraction-1")
    with pytest.raises(ValueError, match="not linked to a message"):
        validate_case_evidence(
            case,
            MESSAGE_TEXT,
            attachment_text_by_id={attachment_id: "Index the column used in the filter."},
            attachment_message_ids_by_id={attachment_id: {"message-outside-episode"}},
        )


def test_attachment_evidence_requires_an_exact_span() -> None:
    case = _case(records=[_record(evidence=[{
        "source_type": "attachment_text",
        "attachment_asset_id": "asset-1",
        "attachment_extraction_id": "extraction-1",
        "exact_span": "Index the column used in the filter.",
    }])])
    attachment_id = ("asset-1", "extraction-1")
    with pytest.raises(ValueError, match="Exact reference span is not present"):
        validate_case_evidence(
            case,
            MESSAGE_TEXT,
            attachment_text_by_id={attachment_id: "Different source content."},
            attachment_message_ids_by_id={attachment_id: {"message-user"}},
        )


def test_valid_message_and_attachment_evidence_are_accepted() -> None:
    message_record = _record()
    attachment_record = _record(
        record_id="reference-attachment",
        evidence=[{
            "source_type": "attachment_text",
            "attachment_asset_id": "asset-1",
            "attachment_extraction_id": "extraction-1",
            "exact_span": "Index the column used in the filter.",
        }],
    )
    case = _case(records=[message_record, attachment_record])
    attachment_id = ("asset-1", "extraction-1")
    validate_case_evidence(
        case,
        MESSAGE_TEXT,
        attachment_text_by_id={attachment_id: "Index the column used in the filter."},
        attachment_message_ids_by_id={attachment_id: {"message-user"}},
    )


def test_dataset_loader_rejects_invalid_json_without_echoing_payload(tmp_path: Path) -> None:
    manifest = tmp_path / "invalid.json"
    manifest.write_text('{"private": "do not echo"} trailing', encoding="utf-8")
    with pytest.raises(EvaluationDatasetLoadError, match="not valid JSON") as error:
        load_dataset_manifest(manifest)
    assert "do not echo" not in str(error.value)


def test_dataset_loader_rejects_invalid_contract_without_echoing_source_data(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "invalid-contract.json"
    payload = _dataset().model_dump(mode="json")
    payload["dataset_id"] = "INVALID ID"
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(EvaluationDatasetLoadError, match="failed validation") as error:
        load_dataset_manifest(manifest)
    assert "Inspect the query plan" not in str(error.value)


def test_dataset_loader_enforces_manifest_size_limit(tmp_path: Path) -> None:
    manifest = tmp_path / "oversized.json"
    with manifest.open("wb") as handle:
        handle.truncate(MAX_DATASET_MANIFEST_BYTES + 1)
    with pytest.raises(EvaluationDatasetLoadError, match="exceeds the"):
        load_dataset_manifest(manifest)


def test_dataset_loader_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    manifest = tmp_path / "duplicate-keys.json"
    manifest.write_text('{"dataset_id": "first", "dataset_id": "second"}', encoding="utf-8")
    with pytest.raises(EvaluationDatasetLoadError, match="duplicate JSON object keys"):
        load_dataset_manifest(manifest)


def test_dataset_loader_handles_missing_manifest_without_exposing_path(tmp_path: Path) -> None:
    missing = tmp_path / "private-location" / "missing.json"
    with pytest.raises(EvaluationDatasetLoadError, match="unavailable") as error:
        load_dataset_manifest(missing)
    assert "private-location" not in str(error.value)


def test_empty_reference_case_is_valid_for_negative_examples() -> None:
    case = _case(records=[])
    dataset = _dataset([case])
    assert dataset.cases[0].records == []
