"""Prepare private evaluation dataset scaffolds from selected local episodes."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from mosaic.db.database import Database
from mosaic.evaluation.annotations import EvaluationDatasetLoadError, load_json_document
from mosaic.evaluation.contracts import (
    CaseAnnotation,
    EvaluationDataset,
    EvaluationSelection,
)
from mosaic.repositories import get_conversation, get_policy_flags
from mosaic.semantic.segmentation import segment_messages


def load_evaluation_selection(path: str | Path) -> EvaluationSelection:
    """Load and validate the user's local case-selection manifest."""

    payload = load_json_document(path)
    try:
        return EvaluationSelection.model_validate(payload)
    except ValidationError as exc:
        issues = [
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors(include_input=False)
        ]
        raise EvaluationDatasetLoadError(
            "Evaluation selection failed validation: " + "; ".join(issues[:10])
        ) from exc


def prepare_evaluation_dataset(
    database: Database,
    *,
    workspace_id: str,
    selection: EvaluationSelection,
) -> EvaluationDataset:
    """Resolve selected episode IDs and source hashes without copying transcript text.

    The database is only queried. This function does not migrate or mutate tables,
    create semantic runs, invoke a model, or change provider permissions.
    """

    conversations: dict[str, dict[str, Any]] = {}
    source_hashes: dict[str, str] = {}
    cases: list[CaseAnnotation] = []

    for selected in selection.cases:
        conversation = conversations.get(selected.conversation_id)
        if conversation is None:
            conversation = get_conversation(database, selected.conversation_id)
            if (
                conversation is None
                or conversation.get("workspace_id") != workspace_id
                or conversation.get("id") != selected.conversation_id
            ):
                raise LookupError(
                    f"Conversation for selected case {selected.case_id} was not found in this workspace"
                )

            provider = str(conversation.get("provider") or "")
            policy = get_policy_flags(database, workspace_id, provider)
            if not policy["allow_store"] or not policy["allow_derive"]:
                raise PermissionError(
                    f"Storage and derivation permissions are required for selected case {selected.case_id}"
                )

            source_artifact_id = conversation.get("source_artifact_id")
            if not source_artifact_id:
                raise ValueError(
                    f"Conversation for selected case {selected.case_id} has no source artifact"
                )
            with closing(database.connect()) as connection:
                connection.execute("PRAGMA query_only = ON")
                source = connection.execute(
                    """SELECT sha256,retention_state,parse_status
                       FROM source_artifacts
                       WHERE id=? AND workspace_id=?""",
                    (str(source_artifact_id), workspace_id),
                ).fetchone()
            if source is None:
                raise LookupError(
                    f"Source artifact for selected case {selected.case_id} was not found"
                )
            if source["retention_state"] != "retain":
                raise PermissionError(
                    f"Source retention is not enabled for selected case {selected.case_id}"
                )
            if source["parse_status"] not in {"complete", "partial"}:
                raise ValueError(
                    f"Source artifact for selected case {selected.case_id} is not parseable"
                )
            source_sha256 = str(source["sha256"] or "")
            if len(source_sha256) != 64:
                raise ValueError(
                    f"Source artifact for selected case {selected.case_id} has no SHA-256 fingerprint"
                )
            conversations[selected.conversation_id] = conversation
            source_hashes[selected.conversation_id] = source_sha256

        episodes = segment_messages(conversation["messages"])
        if selected.episode_no > len(episodes):
            raise ValueError(
                f"Selected episode {selected.episode_no} does not exist in case {selected.case_id}"
            )
        episode = episodes[selected.episode_no - 1]
        if int(episode["episode_no"]) != selected.episode_no:
            raise ValueError(f"Episode numbering is inconsistent for case {selected.case_id}")

        message_ids = [str(message_id) for message_id in episode["message_ids"]]
        if not message_ids:
            raise ValueError(f"Selected episode is empty for case {selected.case_id}")

        cases.append(
            CaseAnnotation(
                case_id=selected.case_id,
                conversation_id=selected.conversation_id,
                episode_no=selected.episode_no,
                episode_message_ids=message_ids,
                split=selected.split,
                pilot_category=selected.pilot_category,
                source_sha256=source_hashes[selected.conversation_id],
                review_status="draft",
                reviewer_ids=[],
                records=[],
            )
        )

    return EvaluationDataset(
        dataset_id=selection.dataset_id,
        dataset_version=selection.dataset_version,
        annotation_schema_version="1.2",
        created_at=datetime.now(timezone.utc),
        cases=cases,
    )
