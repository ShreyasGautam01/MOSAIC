"""Safe local loading and validation of private semantic evaluation datasets."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from mosaic.evaluation.contracts import EvaluationDataset

MAX_DATASET_MANIFEST_BYTES = 10 * 1024 * 1024


class EvaluationDatasetLoadError(ValueError):
    """A local evaluation dataset could not be read or validated safely."""


def load_dataset_manifest(path: str | Path) -> EvaluationDataset:
    """Load one bounded UTF-8 JSON manifest and validate its complete contract.

    The function does not follow data references, load transcript contents, invoke a
    model, access the network, or modify the dataset. Callers should keep private files
    under the repository's ignored local data directory.
    """

    manifest_path = Path(path)
    try:
        size = manifest_path.stat().st_size
    except OSError as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation dataset manifest is unavailable"
        ) from exc

    if size > MAX_DATASET_MANIFEST_BYTES:
        raise EvaluationDatasetLoadError(
            f"Evaluation dataset manifest exceeds the {MAX_DATASET_MANIFEST_BYTES}-byte limit"
        )

    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise EvaluationDatasetLoadError(
            "Evaluation dataset manifest could not be read as UTF-8"
        ) from exc

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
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
