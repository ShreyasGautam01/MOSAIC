"""Safe local loading and validation of private semantic evaluation JSON files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from mosaic.evaluation.contracts import EvaluationDataset

MAX_DATASET_MANIFEST_BYTES = 10 * 1024 * 1024


class EvaluationDatasetLoadError(ValueError):
    """A local evaluation dataset could not be read or validated safely."""


class _DuplicateJsonKeyError(ValueError):
    """Raised when one JSON object contains the same key more than once."""


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous JSON objects instead of silently keeping the last value."""

    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKeyError
        result[key] = value
    return result


def load_json_document(path: str | Path) -> Any:
    """Load one bounded UTF-8 JSON document and reject duplicate object keys.

    The read itself is capped at MAX_DATASET_MANIFEST_BYTES + 1 bytes. Error messages
    never include input paths or payload values. This helper is for private local
    manifests such as dataset selections, run maps and adjudication lists.
    """

    document_path = Path(path)
    try:
        with document_path.open("rb") as handle:
            raw_bytes = handle.read(MAX_DATASET_MANIFEST_BYTES + 1)
    except OSError as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation JSON document is unavailable"
        ) from exc

    if len(raw_bytes) > MAX_DATASET_MANIFEST_BYTES:
        raise EvaluationDatasetLoadError(
            f"Evaluation JSON document exceeds the {MAX_DATASET_MANIFEST_BYTES}-byte limit"
        )

    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeError as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation JSON document could not be decoded as UTF-8"
        ) from exc

    try:
        return json.loads(raw_text, object_pairs_hook=_reject_duplicate_json_keys)
    except _DuplicateJsonKeyError as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation JSON document contains duplicate object keys"
        ) from exc
    except (json.JSONDecodeError, RecursionError) as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation JSON document is not valid JSON"
        ) from exc


def load_dataset_manifest(path: str | Path) -> EvaluationDataset:
    """Load and validate one complete reference dataset manifest."""

    payload = load_json_document(path)
    try:
        return EvaluationDataset.model_validate(payload)
    except ValidationError as exc:
        issues = [
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors(include_input=False)
        ]
        detail = "; ".join(issues[:10])
        raise EvaluationDatasetLoadError(
            f"Evaluation dataset manifest failed validation: {detail}"
        ) from exc
