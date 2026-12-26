"""Safe local loading and validation of private semantic evaluation datasets."""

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


def load_dataset_manifest(path: str | Path) -> EvaluationDataset:
    """Load one bounded UTF-8 JSON manifest and validate its complete contract.

    The read itself is capped at MAX_DATASET_MANIFEST_BYTES + 1 bytes. This avoids a
    size-check/read race and bounds memory use. The function does not follow data
    references, load transcript contents, invoke a model, access the network, or modify
    the dataset. Callers should keep private files under the ignored local data directory.
    """

    manifest_path = Path(path)
    try:
        with manifest_path.open("rb") as handle:
            raw_bytes = handle.read(MAX_DATASET_MANIFEST_BYTES + 1)
    except OSError as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation dataset manifest is unavailable"
        ) from exc

    if len(raw_bytes) > MAX_DATASET_MANIFEST_BYTES:
        raise EvaluationDatasetLoadError(
            f"Evaluation dataset manifest exceeds the {MAX_DATASET_MANIFEST_BYTES}-byte limit"
        )

    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeError as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation dataset manifest could not be decoded as UTF-8"
        ) from exc

    try:
        payload = json.loads(raw_text, object_pairs_hook=_reject_duplicate_json_keys)
    except _DuplicateJsonKeyError as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation dataset manifest contains duplicate JSON object keys"
        ) from exc
    except (json.JSONDecodeError, RecursionError) as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation dataset manifest is not valid JSON"
        ) from exc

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
