"""Persist validated semantic episode analysis as versioned candidate records."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing
from typing import Any

from mosaic.db.database import Database
from mosaic.repositories import json_compact, new_id, utc_now
from mosaic.semantic.contracts import (
    EpisodeAnalysisSubmission,
    EvidenceReference,
    validate_episode_evidence,
)

SEGMENTATION_VERSION = "user_turn_boundary_v1"
PROMPT_VERSION = "episode_semantic_prompt_v1"
IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


class IdempotencyConflict(ValueError):
    """The same idempotency key was reused for a different source input."""


def episode_id_for(conversation_id: str, message_ids: list[str]) -> str:
    identity = json_compact({
        "conversation_id": conversation_id,
        "segmentation_version": SEGMENTATION_VERSION,
        "message_ids": message_ids,
    })
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
    return f"ep_{digest}"


def semantic_input_hash(
    conversation: dict[str, Any],
    episode: dict[str, Any],
    *,
    include_strategies: bool = False,
) -> str:
    messages_by_id = {
        str(message["id"]): message for message in conversation.get("messages", [])
    }
    ordered_messages: list[dict[str, Any]] = []
    for message_id in episode.get("message_ids", []):
        message = messages_by_id.get(str(message_id))
        if message is None:
            raise ValueError("Episode references a message outside this conversation")
        content = str(message.get("content_text") or "")
        ordered_messages.append({
            "id": str(message["id"]),
            "sequence_no": int(message["sequence_no"]),
            "role": str(message["role"]),
            "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        })
    payload = {
        "conversation_id": str(conversation["id"]),
        "conversation_title": str(conversation.get("title") or ""),
        "episode_title": str(episode.get("title") or ""),
        "episode_no": int(episode["episode_no"]),
        "segmentation_version": SEGMENTATION_VERSION,
        "prompt_version": PROMPT_VERSION,
        "schema_version": "1.0",
        "include_strategies": bool(include_strategies),
        "messages": ordered_messages,
    }
    return hashlib.sha256(json_compact(payload).encode("utf-8")).hexdigest()


def _validate_idempotency_key(value: str) -> None:
    if not IDEMPOTENCY_KEY_PATTERN.fullmatch(value):
        raise ValueError("Idempotency-Key must contain 8-128 letters, digits, '.', '_', ':', or '-'")


def _run_payload(connection: Any, run_row: Any, *, replay: bool) -> dict[str, Any]:
    run_id = str(run_row["id"])
    knowledge_rows = connection.execute(
        "SELECT id,kind,status FROM knowledge_items WHERE semantic_run_id=? ORDER BY created_at,id",
        (run_id,),
    ).fetchall()
    observation_count = connection.execute(
        "SELECT COUNT(*) AS count FROM semantic_observations WHERE semantic_run_id=?",
        (run_id,),
    ).fetchone()["count"]
    evidence_count = connection.execute(
        """SELECT COUNT(*) AS count FROM semantic_observation_evidence e
           JOIN semantic_observations o ON o.id=e.semantic_observation_id
           WHERE o.semantic_run_id=?""",
        (run_id,),
    ).fetchone()["count"]
    return {
        "semantic_run_id": run_id,
        "episode_id": str(run_row["episode_id"]),
        "conversation_id": str(run_row["conversation_id"]),
        "analysis_provider": str(run_row["extractor_provider"]),
        "model_label": str(run_row["model_label"]),
        "semantic_run_status": str(run_row["status"]),
        "persisted": True,
        "preview_only": False,
        "idempotent_replay": replay,
        "candidate_knowledge": [dict(row) for row in knowledge_rows],
        "candidate_knowledge_count": len(knowledge_rows),
        "semantic_observation_count": int(observation_count),
        "semantic_evidence_count": int(evidence_count),
        "analysis": json.loads(run_row["output_json"]),
        "redaction_report": json.loads(run_row["redaction_report_json"]),
        "notice": (
            "The validated analysis is saved locally. All derived records remain candidates; "
            "no knowledge item or observation was user-confirmed."
        ),
    }


def find_semantic_run_by_idempotency_key(
    database: Database,
    *,
    workspace_id: str,
    idempotency_key: str,
    input_hash: str,
) -> dict[str, Any] | None:
    _validate_idempotency_key(idempotency_key)
    with closing(database.connect()) as connection:
        row = connection.execute(
            "SELECT * FROM semantic_runs WHERE workspace_id=? AND idempotency_key=?",
            (workspace_id, idempotency_key),
        ).fetchone()
        if row is None:
            return None
        if row["input_hash"] != input_hash:
            raise IdempotencyConflict(
                "This Idempotency-Key has already been used for a different episode input"
            )
        return _run_payload(connection, row, replay=True)


def _all_evidence(analysis: EpisodeAnalysisSubmission) -> list[EvidenceReference]:
    evidence: list[EvidenceReference] = []
    for record in analysis.assertions:
        evidence.extend(record.evidence)
    for record in analysis.reasoning_observations:
        evidence.extend(record.evidence)
    for record in analysis.decisions:
        evidence.extend(record.evidence)
    return evidence


def _resolve_evidence_locators(
    connection: Any,
    *,
    workspace_id: str,
    source_artifact_id: str | None,
    evidence: list[EvidenceReference],
) -> dict[int, str]:
    attachment_links: dict[int, str] = {}
    for item in evidence:
        if item.source_type == "attachment_text":
            if source_artifact_id is None:
                raise ValueError("Attachment evidence requires a source artifact")
            link = connection.execute(
                """SELECT l.id,e.extracted_text,e.extraction_status
                   FROM attachment_asset_extractions l
                   JOIN attachment_extractions e ON e.id=l.extraction_id
                   WHERE l.workspace_id=? AND l.source_artifact_id=?
                     AND l.asset_id=? AND l.extraction_id=?""",
                (
                    workspace_id,
                    source_artifact_id,
                    item.attachment_asset_id,
                    item.attachment_extraction_id,
                ),
            ).fetchone()
            if not link or link["extraction_status"] not in {"extracted", "truncated"}:
                raise ValueError("Attachment evidence does not resolve to extracted text in this source")
            if item.exact_span and item.exact_span not in link["extracted_text"]:
                raise ValueError("Attachment exact_span is not present in the cited extraction")
            attachment_links[id(item)] = str(link["id"])
        elif item.source_type == "experiment_result":
            run = connection.execute(
                """SELECT er.id
                   FROM experiment_runs er
                   JOIN experiments e ON e.id=er.experiment_id
                   WHERE er.id=? AND e.workspace_id=?""",
                (item.experiment_run_id, workspace_id),
            ).fetchone()
            if not run:
                raise ValueError("Experiment evidence does not belong to this workspace")
    return attachment_links


def _insert_observation(
    connection: Any,
    *,
    workspace_id: str,
    conversation_id: str,
    episode_id: str,
    run_id: str,
    observation_type: str,
    actor_role: str,
    interpretation_class: str,
    content_text: str,
    evidence: list[EvidenceReference],
    intent: str = "",
    event_type: str | None = None,
    question_category: str | None = None,
    speech_act: str | None = None,
    reasoning_behavior: str | None = None,
    decision_state: str | None = None,
    outcome_assessment: str | None = None,
    properties: dict[str, Any] | None = None,
    attachment_links: dict[int, str],
    now: str,
) -> str:
    observation_id = new_id()
    connection.execute(
        """INSERT INTO semantic_observations(
            id,workspace_id,conversation_id,episode_id,semantic_run_id,
            observation_type,actor_role,event_type,question_category,speech_act,
            reasoning_behavior,decision_state,outcome_assessment,interpretation_class,
            content_text,intent,properties_json,review_status,created_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'candidate',?)""",
        (
            observation_id,
            workspace_id,
            conversation_id,
            episode_id,
            run_id,
            observation_type,
            actor_role,
            event_type,
            question_category,
            speech_act,
            reasoning_behavior,
            decision_state,
            outcome_assessment,
            interpretation_class,
            content_text,
            intent,
            json_compact(properties or {}),
            now,
        ),
    )
    for item in evidence:
        attachment_link_id = attachment_links.get(id(item))
        connection.execute(
            """INSERT INTO semantic_observation_evidence(
                id,semantic_observation_id,source_type,stance,message_id,
                attachment_link_id,experiment_run_id,exact_span,note,created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                new_id(),
                observation_id,
                item.source_type,
                item.stance,
                item.message_id,
                attachment_link_id,
                item.experiment_run_id,
                item.exact_span,
                item.note,
                now,
            ),
        )
    return observation_id


def persist_episode_analysis(
    database: Database,
    *,
    workspace_id: str,
    conversation_id: str,
    conversation: dict[str, Any],
    episode: dict[str, Any],
    analysis: EpisodeAnalysisSubmission,
    idempotency_key: str,
    input_hash: str,
    redaction_report: dict[str, Any],
    model_label: str,
) -> dict[str, Any]:
    """Persist one validated episode result and all candidate outputs atomically."""

    _validate_idempotency_key(idempotency_key)
    if not re.fullmatch(r"[0-9a-f]{64}", input_hash):
        raise ValueError("Semantic input hash is invalid")

    now = utc_now()
    message_ids = [str(item) for item in episode["message_ids"]]
    if not message_ids or len(message_ids) != len(set(message_ids)):
        raise ValueError("Episode must contain unique source message IDs")
    episode_id = episode_id_for(conversation_id, message_ids)
    output_json = json_compact(analysis.model_dump(mode="json"))
    output_hash = hashlib.sha256(output_json.encode("utf-8")).hexdigest()

    with database.transaction() as connection:
        existing = connection.execute(
            "SELECT * FROM semantic_runs WHERE workspace_id=? AND idempotency_key=?",
            (workspace_id, idempotency_key),
        ).fetchone()
        if existing:
            if existing["input_hash"] != input_hash:
                raise IdempotencyConflict(
                    "This Idempotency-Key has already been used for a different episode input"
                )
            return _run_payload(connection, existing, replay=True)

        conversation_row = connection.execute(
            """SELECT id,workspace_id,provider,source_artifact_id
               FROM conversations WHERE id=? AND workspace_id=?""",
            (conversation_id, workspace_id),
        ).fetchone()
        if not conversation_row:
            raise LookupError("Conversation not found")

        provider_policy = connection.execute(
            """SELECT allow_store,allow_derive,allow_strategy_analysis
               FROM provider_policies
               WHERE workspace_id=? AND provider=? AND product='consumer_chat'""",
            (workspace_id, conversation_row["provider"]),
        ).fetchone()
        if not provider_policy or not provider_policy["allow_store"]:
            raise PermissionError("Local storage permission is disabled for this source")
        if not provider_policy["allow_derive"]:
            raise PermissionError("Semantic derivation is disabled for this source")
        if (
            analysis.reasoning_observations
            or any(item.kind == "strategy_observation" for item in analysis.knowledge_items)
        ) and not provider_policy["allow_strategy_analysis"]:
            raise PermissionError("Strategy analysis is disabled for this source")

        placeholders = ",".join("?" for _ in message_ids)
        rows = connection.execute(
            f"""SELECT id,sequence_no,role,content_text FROM messages
                WHERE conversation_id=? AND id IN ({placeholders})""",
            (conversation_id, *message_ids),
        ).fetchall()
        by_id = {str(row["id"]): row for row in rows}
        if len(by_id) != len(message_ids):
            raise ValueError("Episode includes a message outside this conversation")
        ordered_rows = [by_id[message_id] for message_id in message_ids]
        if [int(row["sequence_no"]) for row in ordered_rows] != sorted(
            int(row["sequence_no"]) for row in ordered_rows
        ):
            raise ValueError("Episode messages are not in canonical source order")
        message_contents = {str(row["id"]): str(row["content_text"]) for row in ordered_rows}
        message_roles = {str(row["id"]): str(row["role"]) for row in ordered_rows}
        validate_episode_evidence(analysis, message_contents, message_roles)

        all_evidence = _all_evidence(analysis)
        attachment_links = _resolve_evidence_locators(
            connection,
            workspace_id=workspace_id,
            source_artifact_id=conversation_row["source_artifact_id"],
            evidence=all_evidence,
        )

        connection.execute(
            """INSERT INTO episodes(
                id,conversation_id,title,episode_type,summary,start_sequence,end_sequence,
                extraction_version,status,metadata_json,created_at
            ) VALUES (?,?,?,'discussion','',?,?,?,'candidate',?,?)
            ON CONFLICT(id) DO UPDATE SET
                title=excluded.title,
                start_sequence=excluded.start_sequence,
                end_sequence=excluded.end_sequence,
                extraction_version=excluded.extraction_version,
                metadata_json=excluded.metadata_json""",
            (
                episode_id,
                conversation_id,
                str(episode.get("title") or f"Episode {episode.get('episode_no', 1)}"),
                int(episode["start_sequence"]),
                int(episode["end_sequence"]),
                SEGMENTATION_VERSION,
                json_compact({
                    "episode_no": int(episode.get("episode_no", 1)),
                    "segmentation_method": episode.get("segmentation_method", SEGMENTATION_VERSION),
                    "message_count": len(message_ids),
                }),
                now,
            ),
        )
        for position, message_id in enumerate(message_ids):
            connection.execute(
                """INSERT INTO episode_messages(episode_id,message_id,position)
                   VALUES (?,?,?)
                   ON CONFLICT(episode_id,message_id) DO NOTHING""",
                (episode_id, message_id, position),
            )

        run_id = new_id()
        validation_report = {
            "message_reference_validation": "passed",
            "speaker_role_validation": "passed",
            "exact_span_validation": "passed",
            "attachment_evidence_count": sum(
                item.source_type == "attachment_text" for item in all_evidence
            ),
            "experiment_evidence_count": sum(
                item.source_type == "experiment_result" for item in all_evidence
            ),
        }
        connection.execute(
            """INSERT INTO semantic_runs(
                id,workspace_id,conversation_id,episode_id,idempotency_key,
                schema_version,prompt_version,segmentation_version,extractor_provider,
                model_label,model_version,input_hash,output_hash,output_json,
                redaction_report_json,validation_report_json,status,created_at,completed_at
            ) VALUES (?,?,?,?,?,?,?,?,? ,?,'unknown',?,?,?,?,?,'completed',?,?)""",
            (
                run_id,
                workspace_id,
                conversation_id,
                episode_id,
                idempotency_key,
                analysis.schema_version,
                PROMPT_VERSION,
                SEGMENTATION_VERSION,
                "local",
                model_label or "unknown",
                input_hash,
                output_hash,
                output_json,
                json_compact(redaction_report),
                json_compact(validation_report),
                now,
                now,
            ),
        )

        for record in analysis.interaction_observations:
            evidence = [
                EvidenceReference(
                    source_type="message",
                    message_id=message_id,
                    stance="context_only",
                )
                for message_id in record.source_message_ids
            ]
            _insert_observation(
                connection,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                episode_id=episode_id,
                run_id=run_id,
                observation_type="interaction",
                actor_role=record.actor_role,
                interpretation_class=record.interpretation_class,
                content_text=record.summary,
                evidence=evidence,
                intent=record.intent,
                event_type=record.event_type,
                question_category=record.question_category,
                properties={"source_message_ids": record.source_message_ids},
                attachment_links={},
                now=now,
            )

        for record in analysis.assertions:
            _insert_observation(
                connection,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                episode_id=episode_id,
                run_id=run_id,
                observation_type="assertion",
                actor_role=record.speaker_role,
                interpretation_class=record.interpretation_class,
                content_text=record.assertion_text,
                evidence=record.evidence,
                speech_act=record.speech_act,
                attachment_links=attachment_links,
                now=now,
            )

        for record in analysis.reasoning_observations:
            _insert_observation(
                connection,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                episode_id=episode_id,
                run_id=run_id,
                observation_type="reasoning",
                actor_role=record.actor_role,
                interpretation_class=record.interpretation_class,
                content_text=record.observation,
                evidence=record.evidence,
                reasoning_behavior=record.behaviour,
                outcome_assessment=record.outcome_assessment,
                attachment_links=attachment_links,
                now=now,
            )

        for record in analysis.decisions:
            _insert_observation(
                connection,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                episode_id=episode_id,
                run_id=run_id,
                observation_type="decision",
                actor_role=record.decision_maker_role,
                interpretation_class=record.interpretation_class,
                content_text=record.decision_text,
                evidence=record.evidence,
                decision_state=record.state,
                properties={
                    "alternatives": record.alternatives,
                    "rationale": record.rationale,
                },
                attachment_links=attachment_links,
                now=now,
            )

        knowledge_items = list(analysis.knowledge_items)
        for question in analysis.open_questions:
            knowledge_items.append({
                "kind": "open_question",
                "scope": "personal",
                "canonical_text": question.question_text,
                "description": "",
                "interpretation_class": question.interpretation_class,
                "source_message_ids": question.source_message_ids,
                "exact_span": None,
                "strategy_labels": [],
            })

        for item in knowledge_items:
            source_ids = item.source_message_ids
            if not source_ids or any(source_id not in message_contents for source_id in source_ids):
                raise ValueError("Knowledge candidate references a message outside this episode")
            exact_span = item.exact_span
            if exact_span and not any(
                exact_span in message_contents[source_id] for source_id in source_ids
            ):
                raise ValueError("Knowledge exact_span is absent from its cited message evidence")

        for item in knowledge_items:
            item_id = new_id()
            item_data = item.model_dump() if hasattr(item, "model_dump") else item
            connection.execute(
                """INSERT INTO knowledge_items(
                    id,workspace_id,kind,scope,canonical_text,description,status,
                    interpretation_class,support_level,extractor_name,extractor_version,
                    properties_json,created_at,updated_at,semantic_run_id
                ) VALUES (?,?,?,?,?,?,'candidate',?,'unassessed','ollama_local',?,?,?,?,?)""",
                (
                    item_id,
                    workspace_id,
                    item_data["kind"],
                    item_data["scope"],
                    item_data["canonical_text"],
                    item_data["description"],
                    item_data["interpretation_class"],
                    PROMPT_VERSION,
                    json_compact({
                        "strategy_labels": item_data.get("strategy_labels", []),
                        "episode_id": episode_id,
                        "analysis_provider": "local",
                    }),
                    now,
                    now,
                    run_id,
                ),
            )
            for source_id in item_data["source_message_ids"]:
                exact_for_source = (
                    item_data.get("exact_span")
                    if item_data.get("exact_span")
                    and item_data["exact_span"] in message_contents[source_id]
                    else None
                )
                connection.execute(
                    """INSERT INTO knowledge_evidence(
                        id,knowledge_item_id,evidence_type,stance,source_artifact_id,
                        conversation_id,message_id,exact_span,note,created_at
                    ) VALUES (?,?,?, 'supports', ?,?,?,?,?,?)""",
                    (
                        new_id(),
                        item_id,
                        "direct_quote" if exact_for_source else "source_paraphrase",
                        conversation_row["source_artifact_id"],
                        conversation_id,
                        source_id,
                        exact_for_source,
                        "Source-grounded episode analysis; candidate requires user review.",
                        now,
                    ),
                )

        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?,'user','semantic_analysis.completed','semantic_run',?,?,?)""",
            (
                new_id(),
                workspace_id,
                run_id,
                json_compact({
                    "conversation_id": conversation_id,
                    "episode_id": episode_id,
                    "observation_count": (
                        len(analysis.interaction_observations)
                        + len(analysis.assertions)
                        + len(analysis.reasoning_observations)
                        + len(analysis.decisions)
                    ),
                    "knowledge_candidate_count": len(knowledge_items),
                    "model": model_label or "unknown",
                }),
                now,
            ),
        )
        run_row = connection.execute(
            "SELECT * FROM semantic_runs WHERE id=?", (run_id,)
        ).fetchone()
        return _run_payload(connection, run_row, replay=False)
