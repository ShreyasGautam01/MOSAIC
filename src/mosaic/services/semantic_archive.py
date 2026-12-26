"""Foreground, resumable semantic analysis over a permitted source archive."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from typing import Any, Callable

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import (
    get_conversation,
    get_policy_flags,
    get_semantic_archive_analysis_job,
    create_semantic_archive_analysis_job,
    begin_semantic_archive_analysis_job,
    checkpoint_semantic_archive_analysis_job,
    pause_semantic_archive_analysis_job,
    cancel_semantic_archive_analysis_job,
    fail_semantic_archive_analysis_job,
)
from mosaic.semantic.contracts import validate_episode_evidence
from mosaic.semantic.episode_analysis import build_episode_analysis_prompt
from mosaic.semantic.ollama import LocalModelUnavailable, analyse_episode_with_ollama
from mosaic.semantic.segmentation import segment_messages
from mosaic.services.semantic_analysis import (
    IdempotencyConflict,
    find_semantic_run_by_idempotency_key,
    load_episode_attachment_inputs,
    persist_episode_analysis,
    semantic_input_hash,
    validate_episode_attachment_evidence,
)

PIPELINE_VERSION = "semantic_archive_episode_v1"


class SemanticArchiveAnalysisError(RuntimeError):
    """A semantic archive job stopped at its last durable episode checkpoint."""


@dataclass(frozen=True, slots=True)
class SemanticArchiveAnalysisOutcome:
    job_id: str
    source_artifact_id: str
    status: str
    completed_episodes: int
    total_episodes: int
    new_runs: int
    replayed_runs: int
    progress: float
    resumed: bool


def _outcome(job: dict[str, Any], *, resumed: bool) -> SemanticArchiveAnalysisOutcome:
    payload = job["payload"]
    return SemanticArchiveAnalysisOutcome(
        job_id=str(job["id"]),
        source_artifact_id=str(job["entity_id"]),
        status=str(job["status"]),
        completed_episodes=int(payload["completed_episodes"]),
        total_episodes=int(payload["total_episodes"]),
        new_runs=int(payload["new_runs"]),
        replayed_runs=int(payload["replayed_runs"]),
        progress=float(job["progress"]),
        resumed=resumed,
    )


async def execute_semantic_archive_analysis(
    database: Database,
    settings: Settings,
    *,
    workspace_id: str,
    source_artifact_id: str,
    confirm_semantic_analysis: bool,
    max_episodes: int | None = None,
    new_job: bool = False,
    progress_callback: Callable[[str, int, int, int], None] | None = None,
) -> SemanticArchiveAnalysisOutcome:
    """Analyse each deterministic episode and checkpoint only after a durable run.

    A crash after semantic persistence but before cursor advancement is safe:
    the next invocation finds the deterministic idempotency key and advances
    the cursor without invoking the model or inserting another semantic run.
    """

    if not confirm_semantic_analysis:
        raise SemanticArchiveAnalysisError(
            "Explicit semantic-analysis confirmation is required; pass --confirm-semantic-analysis."
        )
    if max_episodes is not None and max_episodes < 1:
        raise ValueError("max_episodes must be a positive integer when supplied")

    # The source provider is loaded and checked by the job-creation repository.
    # Resolve the provider first so other imported providers use their own policy.
    with closing(database.connect()) as connection:
        source = connection.execute(
            """SELECT provider,parse_status,retention_state
               FROM source_artifacts WHERE id=? AND workspace_id=?""",
            (source_artifact_id, workspace_id),
        ).fetchone()
    if not source:
        raise LookupError("Source artifact was not found in this workspace")
    provider = str(source["provider"])
    provider_policy = get_policy_flags(database, workspace_id, provider)
    if not provider_policy["allow_store"] or not provider_policy["allow_derive"]:
        raise PermissionError("The source requires local-storage and semantic-derivation permission")
    include_strategies = bool(provider_policy["allow_strategy_analysis"])
    if not settings.ollama_model.strip():
        raise SemanticArchiveAnalysisError(
            "No local model is configured. Set MOSAIC_OLLAMA_MODEL before starting semantic analysis."
        )

    job_id, already_completed = create_semantic_archive_analysis_job(
        database,
        workspace_id=workspace_id,
        source_artifact_id=source_artifact_id,
        prompt_version="episode_semantic_prompt_v2",
        segmentation_version="user_turn_boundary_v1",
        pipeline_version=PIPELINE_VERSION,
        include_strategies=include_strategies,
        new_job=new_job,
    )
    job = get_semantic_archive_analysis_job(database, workspace_id=workspace_id, job_id=job_id)
    if job is None:
        raise LookupError("Semantic archive job could not be loaded")
    if already_completed or job["status"] == "completed":
        return _outcome(job, resumed=True)

    resumed = (
        int(job["payload"]["completed_episodes"]) > 0
        or job["status"] in {"failed", "cancelled", "running"}
    )
    begin_semantic_archive_analysis_job(
        database,
        workspace_id=workspace_id,
        job_id=job_id,
    )
    processed_this_invocation = 0

    try:
        while True:
            job = get_semantic_archive_analysis_job(
                database, workspace_id=workspace_id, job_id=job_id
            )
            if job is None:
                raise LookupError("Semantic archive job disappeared during processing")
            payload = job["payload"]
            conversation_index = int(payload["next_conversation_index"])
            if conversation_index >= len(payload["conversation_manifest"]):
                return _outcome(job, resumed=resumed)
            manifest_entry = payload["conversation_manifest"][conversation_index]
            conversation_id = str(manifest_entry["conversation_id"])
            conversation = get_conversation(database, conversation_id)
            if (
                not conversation
                or conversation["workspace_id"] != workspace_id
                or conversation["source_artifact_id"] != source_artifact_id
                or conversation["provider"] != provider
            ):
                raise ValueError("A conversation no longer matches the semantic job source manifest")

            episodes = segment_messages(conversation["messages"])
            expected_episode_count = int(manifest_entry["episode_count"])
            if len(episodes) != expected_episode_count:
                raise ValueError(
                    "Conversation segmentation changed since this job was created; pass --new-job."
                )

            episode_no = int(payload["next_episode_no"])
            while episode_no <= expected_episode_count:
                current_policy = get_policy_flags(database, workspace_id, provider)
                if not current_policy["allow_store"] or not current_policy["allow_derive"]:
                    raise PermissionError("Storage or derivation permission was revoked during the job")
                if bool(current_policy["allow_strategy_analysis"]) != include_strategies:
                    raise PermissionError(
                        "Strategy-analysis permission changed during the job; create a new job"
                    )

                episode = episodes[episode_no - 1]
                attachments, attachment_report = load_episode_attachment_inputs(
                    database,
                    workspace_id=workspace_id,
                    conversation=conversation,
                    episode=episode,
                )
                prompt, redaction_report = build_episode_analysis_prompt(
                    conversation,
                    episode,
                    include_strategies=include_strategies,
                    attachments=attachments,
                )
                redaction_report["attachment_source_report"] = attachment_report
                input_hash = semantic_input_hash(
                    conversation,
                    episode,
                    include_strategies=include_strategies,
                    attachments=attachments,
                )
                idempotency_key = (
                    f"sa:{job_id}:{conversation_id}:{episode_no}"
                )
                existing = find_semantic_run_by_idempotency_key(
                    database,
                    workspace_id=workspace_id,
                    idempotency_key=idempotency_key,
                    input_hash=input_hash,
                )
                replayed = existing is not None
                if not replayed:
                    analysis = await analyse_episode_with_ollama(settings, prompt)
                    episode_message_ids = set(str(value) for value in episode["message_ids"])
                    episode_messages = [
                        message for message in conversation["messages"]
                        if str(message["id"]) in episode_message_ids
                    ]
                    message_contents = {
                        str(message["id"]): str(message["content_text"])
                        for message in episode_messages
                    }
                    message_roles = {
                        str(message["id"]): str(message["role"])
                        for message in episode_messages
                    }
                    validate_episode_evidence(analysis, message_contents, message_roles)
                    validate_episode_attachment_evidence(analysis, attachments)
                    persist_episode_analysis(
                        database,
                        workspace_id=workspace_id,
                        conversation_id=conversation_id,
                        episode=episode,
                        analysis=analysis,
                        attachments=attachments,
                        idempotency_key=idempotency_key,
                        input_hash=input_hash,
                        redaction_report=redaction_report,
                        model_label=settings.ollama_model,
                    )

                if episode_no >= expected_episode_count:
                    next_conversation_index = conversation_index + 1
                    next_episode_no = 1
                else:
                    next_conversation_index = conversation_index
                    next_episode_no = episode_no + 1
                checkpoint = checkpoint_semantic_archive_analysis_job(
                    database,
                    workspace_id=workspace_id,
                    job_id=job_id,
                    expected_conversation_index=conversation_index,
                    expected_episode_no=episode_no,
                    next_conversation_index=next_conversation_index,
                    next_episode_no=next_episode_no,
                    replayed=replayed,
                )
                processed_this_invocation += 1
                if progress_callback:
                    progress_callback(
                        str(conversation["title"]),
                        episode_no,
                        int(checkpoint["payload"]["completed_episodes"]),
                        int(checkpoint["payload"]["total_episodes"]),
                    )
                if checkpoint["status"] == "completed":
                    final_job = get_semantic_archive_analysis_job(
                        database, workspace_id=workspace_id, job_id=job_id
                    )
                    if final_job is None:
                        raise LookupError("Semantic archive job disappeared after completion")
                    return _outcome(final_job, resumed=resumed)
                if max_episodes is not None and processed_this_invocation >= max_episodes:
                    pause_semantic_archive_analysis_job(
                        database,
                        workspace_id=workspace_id,
                        job_id=job_id,
                    )
                    paused_job = get_semantic_archive_analysis_job(
                        database, workspace_id=workspace_id, job_id=job_id
                    )
                    if paused_job is None:
                        raise LookupError("Semantic archive job disappeared after pause")
                    return _outcome(paused_job, resumed=resumed)
                episode_no += 1
    except KeyboardInterrupt:
        cancel_semantic_archive_analysis_job(
            database, workspace_id=workspace_id, job_id=job_id
        )
        raise
    except (LocalModelUnavailable, IdempotencyConflict, PermissionError, LookupError, ValueError, RuntimeError) as exc:
        fail_semantic_archive_analysis_job(
            database,
            workspace_id=workspace_id,
            job_id=job_id,
            error_code=type(exc).__name__,
            safe_message="Semantic analysis stopped. Rerun the same command to resume from the last completed episode.",
        )
        raise SemanticArchiveAnalysisError(str(exc)) from exc
