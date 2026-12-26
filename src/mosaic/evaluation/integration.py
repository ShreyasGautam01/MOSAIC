"""Read-only integration between annotated cases and persisted semantic runs."""

from __future__ import annotations

import hashlib
import json
from contextlib import closing
from dataclasses import dataclass
from typing import Mapping, Sequence

from mosaic.db.database import Database
from mosaic.evaluation.contracts import (
    CaseAdjudication,
    DatasetSplit,
    EvaluationDataset,
    PredictionCase,
)
from mosaic.evaluation.metrics import EvaluationReport, evaluate_dataset
from mosaic.evaluation.predictions import prediction_case_from_analysis
from mosaic.repositories import get_conversation, get_policy_flags
from mosaic.semantic.contracts import EpisodeAnalysisSubmission, validate_episode_evidence
from mosaic.semantic.segmentation import segment_messages
from mosaic.services.semantic_analysis import (
    PROMPT_VERSION,
    SEGMENTATION_VERSION,
    load_episode_attachment_inputs,
    semantic_input_hash,
    validate_episode_attachment_evidence,
)


@dataclass(frozen=True, slots=True)
class SavedEvaluationInputs:
    """Canonical source context and saved model predictions for one selected split."""

    predictions: tuple[PredictionCase, ...]
    message_text_by_case: Mapping[str, Mapping[str, str]]
    attachment_text_by_case: Mapping[str, Mapping[tuple[str, str], str]]
    attachment_message_ids_by_case: Mapping[
        str, Mapping[tuple[str, str], set[str]]
    ]


def load_saved_evaluation_inputs(
    database: Database,
    *,
    workspace_id: str,
    dataset: EvaluationDataset,
    semantic_run_ids: Mapping[str, str],
    split: DatasetSplit,
) -> SavedEvaluationInputs:
    """Load selected, persisted semantic runs and exact source evidence without writes.

    The caller must explicitly map every case in the selected split to one semantic
    run ID. The loader does not guess the latest run, invoke inference, create jobs,
    mutate data, or persist reports.

    It rechecks workspace ownership, current source retention and derive permissions,
    the original archive SHA-256, episode membership, stored output SHA-256, model
    output schema, message evidence, and currently available attachment extractions.
    """

    selected_cases = [case for case in dataset.cases if case.split == split]
    if not selected_cases:
        raise ValueError(f"The dataset contains no cases in the requested split: {split}")

    expected_case_ids = {case.case_id for case in selected_cases}
    if set(semantic_run_ids) != expected_case_ids:
        raise ValueError(
            "Semantic run IDs must be supplied for exactly the selected dataset cases"
        )
    if any(not semantic_run_ids[case_id].strip() for case_id in expected_case_ids):
        raise ValueError("Semantic run IDs cannot be blank")

    predictions: list[PredictionCase] = []
    message_text_by_case: dict[str, dict[str, str]] = {}
    attachment_text_by_case: dict[str, dict[tuple[str, str], str]] = {}
    attachment_message_ids_by_case: dict[
        str, dict[tuple[str, str], set[str]]
    ] = {}

    for case in selected_cases:
        conversation = get_conversation(database, case.conversation_id)
        if (
            conversation is None
            or conversation.get("workspace_id") != workspace_id
            or conversation.get("id") != case.conversation_id
        ):
            raise LookupError(
                f"Conversation for evaluation case {case.case_id} was not found in this workspace"
            )
        provider = str(conversation.get("provider") or "")
        policy = get_policy_flags(database, workspace_id, provider)
        if not policy["allow_store"] or not policy["allow_derive"]:
            raise PermissionError(
                f"Storage and derivation permissions are required for evaluation case {case.case_id}"
            )

        with closing(database.connect()) as connection:
            connection.execute("PRAGMA query_only = ON")
            run = connection.execute(
                """SELECT
                       sr.id,sr.workspace_id,sr.conversation_id,sr.episode_id,
                       sr.schema_version,sr.prompt_version,sr.segmentation_version,
                       sr.extractor_provider,sr.model_label,sr.model_version,
                       sr.input_hash,sr.output_hash,sr.output_json,sr.status,
                       c.source_artifact_id,s.sha256 AS source_sha256,
                       s.retention_state,s.parse_status,
                       ep.id AS verified_episode_id
                   FROM semantic_runs sr
                   JOIN conversations c
                     ON c.id=sr.conversation_id AND c.workspace_id=sr.workspace_id
                   JOIN source_artifacts s
                     ON s.id=c.source_artifact_id AND s.workspace_id=c.workspace_id
                   JOIN episodes ep
                     ON ep.id=sr.episode_id AND ep.conversation_id=sr.conversation_id
                   WHERE sr.id=? AND sr.workspace_id=? AND sr.conversation_id=?""",
                (semantic_run_ids[case.case_id], workspace_id, case.conversation_id),
            ).fetchone()
            if run is None:
                raise LookupError(
                    f"Semantic run for evaluation case {case.case_id} was not found in this workspace"
                )
            if run["status"] not in {"completed", "superseded"}:
                raise ValueError(
                    f"Semantic run for evaluation case {case.case_id} is not completed"
                )
            if run["retention_state"] != "retain":
                raise PermissionError(
                    f"Source retention is not enabled for evaluation case {case.case_id}"
                )
            if run["parse_status"] not in {"complete", "partial"}:
                raise ValueError(
                    f"Source artifact for evaluation case {case.case_id} is not parseable"
                )
            if not run["source_sha256"]:
                raise ValueError(
                    f"Source artifact for evaluation case {case.case_id} has no fingerprint"
                )
            if str(run["source_sha256"]) != case.source_sha256:
                raise ValueError(
                    f"Source fingerprint changed for evaluation case {case.case_id}"
                )

            episode_rows = connection.execute(
                """SELECT m.id,m.content_text,m.role
                   FROM episode_messages em
                   JOIN messages m ON m.id=em.message_id
                   WHERE em.episode_id=? AND m.conversation_id=?
                   ORDER BY em.position""",
                (str(run["episode_id"]), case.conversation_id),
            ).fetchall()
            stored_episode_message_ids = [str(row["id"]) for row in episode_rows]
            if stored_episode_message_ids != case.episode_message_ids:
                raise ValueError(
                    f"Persisted episode membership changed for evaluation case {case.case_id}"
                )

            output_json = str(run["output_json"])
            actual_output_hash = hashlib.sha256(output_json.encode("utf-8")).hexdigest()
            if actual_output_hash != str(run["output_hash"]):
                raise ValueError(
                    f"Stored semantic output failed its integrity check for case {case.case_id}"
                )

        if str(run["segmentation_version"]) != SEGMENTATION_VERSION:
            raise ValueError(
                f"Unsupported segmentation version for evaluation case {case.case_id}"
            )
        if str(run["prompt_version"]) != PROMPT_VERSION:
            raise ValueError(
                f"Unsupported prompt version for evaluation case {case.case_id}"
            )
        current_episodes = segment_messages(conversation["messages"])
        if case.episode_no > len(current_episodes):
            raise ValueError(
                f"Episode number changed for evaluation case {case.case_id}"
            )
        current_episode = current_episodes[case.episode_no - 1]
        current_message_ids = [
            str(message_id) for message_id in current_episode["message_ids"]
        ]
        if (
            int(current_episode["episode_no"]) != case.episode_no
            or current_message_ids != case.episode_message_ids
        ):
            raise ValueError(
                f"Deterministic episode segmentation changed for evaluation case {case.case_id}"
            )

        message_texts = {
            str(row["id"]): str(row["content_text"])
            for row in episode_rows
        }
        message_roles = {
            str(row["id"]): str(row["role"])
            for row in episode_rows
        }
        try:
            analysis = EpisodeAnalysisSubmission.model_validate(json.loads(output_json))
        except (json.JSONDecodeError, ValueError):
            raise ValueError(
                f"Stored semantic output does not match its declared schema for case {case.case_id}"
            ) from None
        if analysis.schema_version != str(run["schema_version"]):
            raise ValueError(
                f"Stored semantic schema version does not match for case {case.case_id}"
            )

        validate_episode_evidence(analysis, message_texts, message_roles)
        attachment_inputs, _ = load_episode_attachment_inputs(
            database,
            workspace_id=workspace_id,
            conversation=conversation,
            episode={
                "episode_no": case.episode_no,
                "message_ids": case.episode_message_ids,
            },
        )
        validate_episode_attachment_evidence(analysis, attachment_inputs)
        if (
            analysis.reasoning_observations
            or any(item.kind == "strategy_observation" for item in analysis.knowledge_items)
        ) and not policy["allow_strategy_analysis"]:
            raise PermissionError(
                f"Current strategy-analysis permission is disabled for evaluation case {case.case_id}"
            )

        current_input_hash = semantic_input_hash(
            conversation,
            current_episode,
            include_strategies=bool(policy["allow_strategy_analysis"]),
            attachments=attachment_inputs,
        )
        if current_input_hash != str(run["input_hash"]):
            raise ValueError(
                f"Semantic source inputs or analysis permissions changed for evaluation case {case.case_id}"
            )

        prediction = prediction_case_from_analysis(
            case_id=case.case_id,
            source_sha256=case.source_sha256,
            semantic_run_id=str(run["id"]),
            prompt_version=str(run["prompt_version"]),
            segmentation_version=str(run["segmentation_version"]),
            model_label=str(run["model_label"]),
            model_version=str(run["model_version"]),
            analysis=analysis,
            stored_output_sha256=str(run["output_hash"]),
        )
        predictions.append(prediction)

        message_text_by_case[case.case_id] = message_texts
        attachment_text_by_case[case.case_id] = {
            (str(item["asset_id"]), str(item["extraction_id"])): str(item["extracted_text"])
            for item in attachment_inputs
        }
        attachment_message_ids_by_case[case.case_id] = {
            (str(item["asset_id"]), str(item["extraction_id"])): {
                str(message_id) for message_id in item["message_ids"]
            }
            for item in attachment_inputs
        }

    return SavedEvaluationInputs(
        predictions=tuple(predictions),
        message_text_by_case=message_text_by_case,
        attachment_text_by_case=attachment_text_by_case,
        attachment_message_ids_by_case=attachment_message_ids_by_case,
    )


def evaluate_saved_dataset(
    database: Database,
    *,
    workspace_id: str,
    dataset: EvaluationDataset,
    semantic_run_ids: Mapping[str, str],
    adjudications: Sequence[CaseAdjudication],
    split: DatasetSplit,
) -> EvaluationReport:
    """Evaluate exact saved runs against annotations using read-only source loading."""

    inputs = load_saved_evaluation_inputs(
        database,
        workspace_id=workspace_id,
        dataset=dataset,
        semantic_run_ids=semantic_run_ids,
        split=split,
    )
    return evaluate_dataset(
        dataset,
        inputs.predictions,
        adjudications,
        split=split,
        message_text_by_case=inputs.message_text_by_case,
        attachment_text_by_case=inputs.attachment_text_by_case,
        attachment_message_ids_by_case=inputs.attachment_message_ids_by_case,
    )
