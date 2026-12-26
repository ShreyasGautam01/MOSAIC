"""Small explicit SQLite repositories; transactions stay visible at service boundaries."""

from __future__ import annotations

from contextlib import closing

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from mosaic.db.database import Database
from mosaic.schemas import CanonicalConversation


def new_id() -> str:
    return str(uuid.uuid4())


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def json_compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def ensure_default_workspace(database: Database) -> str:
    with database.transaction() as connection:
        row = connection.execute(
            "SELECT id FROM workspaces ORDER BY created_at LIMIT 1"
        ).fetchone()
        if row:
            return str(row["id"])
        workspace_id = new_id()
        now = utc_now()
        connection.execute(
            "INSERT INTO workspaces(id,name,description,default_scope,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (workspace_id, "Personal workspace", "Private local Mosaic workspace", "personal", now, now),
        )
        return workspace_id


def get_provider_policy(database: Database, workspace_id: str, provider: str) -> dict[str, Any] | None:
    with closing(database.connect()) as connection:
        row = connection.execute(
            "SELECT * FROM provider_policies WHERE workspace_id=? AND provider=? "
            "AND product='consumer_chat'",
            (workspace_id, provider),
        ).fetchone()
        return dict(row) if row else None


def record_user_permissions(
    database: Database,
    workspace_id: str,
    provider: str,
    *,
    allow_store: bool,
    allow_index: bool,
    allow_derive: bool,
    allow_strategy_analysis: bool,
    allow_cross_provider_transfer: bool,
    allow_attachment_index: bool | None = None,
) -> None:
    """Persist local data permissions without coupling attachment and message indexing.

    None preserves an existing attachment-index choice for callers that have not
    adopted the narrower permission yet. New provider rows default it to disabled.
    """
    now = utc_now()
    note = (
        "User-configured local data permissions. These settings record the user's choice; "
        "they are not a legal determination or provider policy review. Provider status remains unreviewed."
    )
    with database.transaction() as connection:
        connection.execute(
            """INSERT INTO provider_policies(
                id,workspace_id,provider,product,policy_status,allow_store,allow_index,
                allow_attachment_index,allow_derive,allow_strategy_analysis,allow_cross_provider_transfer,
                allow_model_training,notes,created_at,updated_at
            ) VALUES (?,?,?,'consumer_chat','unreviewed',?,?,?,?,?,?,0,?,?,?)
            ON CONFLICT(workspace_id,provider,product) DO UPDATE SET
                allow_store=excluded.allow_store,
                allow_index=excluded.allow_index,
                allow_attachment_index=COALESCE(?,provider_policies.allow_attachment_index),
                allow_derive=excluded.allow_derive,
                allow_strategy_analysis=excluded.allow_strategy_analysis,
                allow_cross_provider_transfer=excluded.allow_cross_provider_transfer,
                notes=excluded.notes,
                updated_at=excluded.updated_at""",
            (
                new_id(), workspace_id, provider, int(allow_store), int(allow_index),
                int(bool(allow_attachment_index)), int(allow_derive), int(allow_strategy_analysis),
                int(allow_cross_provider_transfer), note, now, now,
                int(allow_attachment_index) if allow_attachment_index is not None else None,
            ),
        )



def record_provider_policy_review(
    database: Database,
    workspace_id: str,
    provider: str,
    *,
    policy_url: str,
    policy_version: str,
    policy_status: str,
    notes: str,
) -> dict[str, Any]:
    """Record the user's policy review attestation; Mosaic does not make a legal determination."""
    if policy_status not in {"allowed_with_conditions", "restricted", "prohibited"}:
        raise ValueError("Unsupported policy review status")
    if not notes.strip():
        raise ValueError("Record the relevant conditions, restrictions, or reason")
    now = utc_now()
    with database.transaction() as connection:
        connection.execute(
            """INSERT INTO provider_policies(
                id,workspace_id,provider,product,policy_url,reviewed_at,reviewed_by,
                policy_version,policy_status,allow_store,allow_index,allow_derive,
                allow_strategy_analysis,allow_cross_provider_transfer,allow_model_training,
                notes,created_at,updated_at
            ) VALUES (?,?,?,'consumer_chat',?,?, 'local_user',?,?,0,0,0,0,0,0,?,?,?)
            ON CONFLICT(workspace_id,provider,product) DO UPDATE SET
                policy_url=excluded.policy_url,
                reviewed_at=excluded.reviewed_at,
                reviewed_by=excluded.reviewed_by,
                policy_version=excluded.policy_version,
                policy_status=excluded.policy_status,
                notes=excluded.notes,
                updated_at=excluded.updated_at""",
            (new_id(), workspace_id, provider, policy_url, now, policy_version,
             policy_status, notes.strip(), now, now),
        )
        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?,?,?,?,?,?,?)""",
            (new_id(), workspace_id, "user", "provider_policy.reviewed", "provider_policy",
             provider, json_compact({"policy_status": policy_status, "policy_version": policy_version,
                                    "policy_url": policy_url}), now),
        )
        row = connection.execute(
            """SELECT provider,policy_url,reviewed_at,reviewed_by,policy_version,policy_status,notes
               FROM provider_policies WHERE workspace_id=? AND provider=? AND product='consumer_chat'""",
            (workspace_id, provider),
        ).fetchone()
        return dict(row)


def require_provider_transfer_review(
    database: Database, workspace_id: str, source_provider: str, destination_provider: str
) -> None:
    """Require user-recorded policy review for every external provider in a handoff."""
    providers = {source_provider, destination_provider} - {"manual", "local"}
    for provider in providers:
        policy = get_provider_policy(database, workspace_id, provider)
        if not policy or policy["policy_status"] != "allowed_with_conditions":
            raise PermissionError(
                f"Provider policy review for {provider} is not marked allowed_with_conditions"
            )


def find_duplicate_source(database: Database, workspace_id: str, sha256: str) -> dict[str, Any] | None:
    with closing(database.connect()) as connection:
        row = connection.execute(
            "SELECT id,provider,parse_status FROM source_artifacts WHERE workspace_id=? AND sha256=?",
            (workspace_id, sha256),
        ).fetchone()
        return dict(row) if row else None


def persist_import(
    database: Database,
    *,
    workspace_id: str,
    provider: str,
    source_type: str,
    filename: str | None,
    storage_relpath: str,
    source_bytes: bytes,
    conversations: list[CanonicalConversation],
    parser_name: str,
    warnings: list[str],
) -> tuple[str, int, int]:
    now = utc_now()
    artifact_id = new_id()
    total_messages = sum(len(item.messages) for item in conversations)
    with database.transaction() as connection:
        connection.execute(
            """INSERT INTO source_artifacts(
                id,workspace_id,provider,source_type,original_filename,storage_relpath,
                sha256,byte_size,mime_type,imported_at,parser_name,parser_version,
                parse_status,policy_status,retention_state,metadata_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'unreviewed','retain',?)""",
            (
                artifact_id, workspace_id, provider, source_type, filename, storage_relpath,
                hashlib.sha256(source_bytes).hexdigest(), len(source_bytes),
                "application/zip" if source_type == "archive" else "text/plain",
                now, parser_name, "0.1.0", "complete", json_compact({"warnings": warnings}),
            ),
        )
        for conversation in conversations:
            conversation_id = new_id()
            content_hash = hashlib.sha256(
                "\n".join(message.content_text for message in conversation.messages).encode("utf-8")
            ).hexdigest()
            connection.execute(
                """INSERT INTO conversations(
                    id,workspace_id,source_artifact_id,provider,provider_conversation_id,
                    title,started_at,ended_at,imported_at,content_hash,metadata_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    conversation_id, workspace_id, artifact_id, provider,
                    conversation.provider_conversation_id, conversation.title,
                    conversation.started_at.isoformat() if conversation.started_at else None,
                    conversation.ended_at.isoformat() if conversation.ended_at else None,
                    now, content_hash, json_compact(conversation.metadata),
                ),
            )
            message_id_by_node: dict[str, str] = {}
            message_ids_by_provider: dict[str, list[str]] = {}
            deferred_parents: list[tuple[str, str | None, str | None]] = []
            for message in conversation.messages:
                message_id = new_id()
                provider_message_id = message.provider_message_id or message_id
                metadata = dict(message.metadata)
                node_id = metadata.get("node_id")
                parent_node_id = metadata.get("parent_node_id")
                if node_id is not None:
                    message_id_by_node[str(node_id)] = message_id
                message_ids_by_provider.setdefault(provider_message_id, []).append(message_id)
                if parent_node_id is not None or message.parent_provider_message_id:
                    deferred_parents.append((
                        message_id,
                        str(parent_node_id) if parent_node_id is not None else None,
                        message.parent_provider_message_id,
                    ))
                content_hash_message = hashlib.sha256(message.content_text.encode("utf-8")).hexdigest()
                connection.execute(
                    """INSERT INTO messages(
                        id,conversation_id,provider_message_id,parent_message_id,sequence_no,
                        role,author_label,model_label,created_at,content_text,content_hash,
                        modality,metadata_json
                    ) VALUES (?,?,?,NULL,?,?,?,?,?,?,?,?,?)""",
                    (
                        message_id, conversation_id, provider_message_id, message.sequence_no,
                        message.role, message.author_label, message.model_label,
                        message.created_at.isoformat() if message.created_at else None,
                        message.content_text, content_hash_message, message.modality,
                        json_compact(metadata),
                    ),
                )
            for child_id, parent_node_id, parent_provider_id in deferred_parents:
                parent_id: str | None = None
                if parent_node_id is not None:
                    parent_id = message_id_by_node.get(parent_node_id)
                elif parent_provider_id:
                    candidates = message_ids_by_provider.get(parent_provider_id, [])
                    if len(candidates) == 1:
                        parent_id = candidates[0]
                if parent_id and parent_id != child_id:
                    connection.execute(
                        "UPDATE messages SET parent_message_id=? WHERE id=?",
                        (parent_id, child_id),
                    )
        connection.execute(
            "INSERT INTO audit_events(id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                new_id(), workspace_id, "user", "conversation.imported", "source_artifact",
                artifact_id, json_compact({"provider": provider, "conversations": len(conversations),
                                           "messages": total_messages}), now,
            ),
        )
    return artifact_id, len(conversations), total_messages


def list_imports(database: Database, workspace_id: str) -> list[dict[str, Any]]:
    with closing(database.connect()) as connection:
        rows = connection.execute(
            """SELECT s.id,s.provider,s.source_type,s.original_filename,s.byte_size,
                      s.imported_at,s.parse_status,s.policy_status,
                      COUNT(DISTINCT c.id) AS conversation_count,
                      COUNT(m.id) AS message_count
               FROM source_artifacts s
               LEFT JOIN conversations c ON c.source_artifact_id=s.id
               LEFT JOIN messages m ON m.conversation_id=c.id
               WHERE s.workspace_id=? AND s.retention_state!='deleted'
               GROUP BY s.id ORDER BY s.imported_at DESC""",
            (workspace_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def list_conversations(database: Database, workspace_id: str, limit: int = 100) -> list[dict[str, Any]]:
    with closing(database.connect()) as connection:
        rows = connection.execute(
            """SELECT c.id,c.provider,c.title,c.started_at,c.ended_at,c.imported_at,
                      COUNT(m.id) AS message_count
               FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id
               WHERE c.workspace_id=? GROUP BY c.id
               ORDER BY COALESCE(c.started_at,c.imported_at) DESC LIMIT ?""",
            (workspace_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def get_conversation(database: Database, conversation_id: str) -> dict[str, Any] | None:
    with closing(database.connect()) as connection:
        conversation = connection.execute(
            """SELECT c.*,s.original_filename,s.id AS artifact_id
               FROM conversations c LEFT JOIN source_artifacts s ON s.id=c.source_artifact_id
               WHERE c.id=?""",
            (conversation_id,),
        ).fetchone()
        if not conversation:
            return None
        messages = connection.execute(
            """SELECT id,provider_message_id,parent_message_id,sequence_no,role,author_label,
                      model_label,created_at,content_text,modality,metadata_json
               FROM messages WHERE conversation_id=? ORDER BY sequence_no""",
            (conversation_id,),
        ).fetchall()
        result = dict(conversation)
        result["metadata"] = json.loads(result.pop("metadata_json") or "{}")
        result["messages"] = []
        for row in messages:
            item = dict(row)
            item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
            result["messages"].append(item)
        return result


def search_messages(database: Database, workspace_id: str, query: str, limit: int = 30) -> list[dict[str, Any]]:
    import re

    terms = re.findall(r"[\w-]{2,80}", query, flags=re.UNICODE)[:12]
    if not terms:
        return []
    fts_query = " AND ".join(f'"{term.replace(chr(34), "")}"' for term in terms)
    with closing(database.connect()) as connection:
        rows = connection.execute(
            """SELECT m.id AS message_id,m.conversation_id,m.sequence_no,m.role,
                      c.title,c.provider,substr(m.content_text,1,360) AS excerpt,
                      bm25(messages_fts) AS rank
               FROM messages_fts
               JOIN messages m ON m.id=messages_fts.message_id
               JOIN conversations c ON c.id=m.conversation_id
               WHERE messages_fts MATCH ? AND c.workspace_id=?
               ORDER BY rank LIMIT ?""",
            (fts_query, workspace_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def get_policy_flags(database: Database, workspace_id: str, provider: str) -> dict[str, bool]:
    row = get_provider_policy(database, workspace_id, provider)
    if not row:
        return {
            "allow_store": False,
            "allow_index": False,
            "allow_attachment_index": False,
            "allow_derive": False,
            "allow_strategy_analysis": False,
            "allow_cross_provider_transfer": False,
        }
    return {
        name: bool(row[name])
        for name in (
            "allow_store", "allow_index", "allow_attachment_index", "allow_derive",
            "allow_strategy_analysis", "allow_cross_provider_transfer",
        )
    }


def search_knowledge(database: Database, workspace_id: str, query: str, limit: int = 30) -> list[dict[str, Any]]:
    import re

    terms = re.findall(r"[\w-]{2,80}", query, flags=re.UNICODE)[:12]
    if not terms:
        return []
    fts_query = " AND ".join(f'"{term.replace(chr(34), "")}"' for term in terms)
    with closing(database.connect()) as connection:
        rows = connection.execute(
            """SELECT k.id,k.kind,k.scope,k.canonical_text,k.description,k.status,
                      bm25(knowledge_fts) AS rank
               FROM knowledge_fts JOIN knowledge_items k
                 ON k.id=knowledge_fts.knowledge_item_id
               WHERE knowledge_fts MATCH ? AND k.workspace_id=?
               ORDER BY rank LIMIT ?""",
            (fts_query, workspace_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]



def create_analysis_handoff(
    database: Database,
    *,
    workspace_id: str,
    conversation_id: str,
    source_provider: str,
    destination_provider: str,
    content_hash: str,
    redaction_report: dict[str, Any],
) -> str:
    """Create a short-lived, single-use server-issued handoff capability."""
    handoff_id = new_id()
    now = datetime.now(UTC)
    with database.transaction() as connection:
        conversation = connection.execute(
            "SELECT provider FROM conversations WHERE id=? AND workspace_id=?",
            (conversation_id, workspace_id),
        ).fetchone()
        if not conversation or conversation["provider"] != source_provider:
            raise LookupError("Conversation not found or source provider changed")
        connection.execute(
            """INSERT INTO analysis_handoffs(
                id,workspace_id,conversation_id,source_provider,destination_provider,
                status,content_hash,redaction_report_json,created_at,expires_at
            ) VALUES (?,?,?,?,?,'prepared',?,?,?,?)""",
            (handoff_id, workspace_id, conversation_id, source_provider, destination_provider,
             content_hash, json_compact(redaction_report), now.isoformat(),
             (now + timedelta(hours=24)).isoformat()),
        )
        connection.execute(
            "INSERT INTO audit_events(id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (new_id(), workspace_id, "user", "analysis_handoff.prepared", "analysis_handoff",
             handoff_id, json_compact({"source_provider": source_provider,
                                      "destination_provider": destination_provider}), now.isoformat()),
        )
    return handoff_id


def get_analysis_handoff(
    database: Database, *, workspace_id: str, conversation_id: str, handoff_id: str
) -> dict[str, Any] | None:
    with closing(database.connect()) as connection:
        row = connection.execute(
            """SELECT * FROM analysis_handoffs
               WHERE id=? AND workspace_id=? AND conversation_id=?""",
            (handoff_id, workspace_id, conversation_id),
        ).fetchone()
        return dict(row) if row else None

def create_analysis_candidates(
    database: Database,
    *,
    workspace_id: str,
    conversation_id: str,
    summary: str,
    items: list[dict[str, Any]],
    analysis_provider: str = "manual",
    handoff_id: str | None = None,
    confirm_local_storage: bool = False,
    confirm_manual_authorship: bool = False,
) -> list[dict[str, str]]:
    """Persist source-linked candidates and atomically consume an optional handoff.

    External provider attribution is derived only from a valid server-issued handoff,
    never from client-supplied provider labels.
    """
    now = utc_now()
    created: list[dict[str, str]] = []
    with database.transaction() as connection:
        conv = connection.execute(
            "SELECT source_artifact_id,provider FROM conversations WHERE id=? AND workspace_id=?",
            (conversation_id, workspace_id),
        ).fetchone()
        if not conv:
            raise LookupError("Conversation not found")

        source_provider = str(conv["provider"])
        effective_provider = analysis_provider if analysis_provider in {"manual", "local"} else "manual"
        if handoff_id:
            handoff = connection.execute(
                """SELECT * FROM analysis_handoffs
                   WHERE id=? AND workspace_id=? AND conversation_id=?""",
                (handoff_id, workspace_id, conversation_id),
            ).fetchone()
            if not handoff:
                raise ValueError("Unknown analysis handoff")
            if handoff["status"] != "prepared":
                raise ValueError("Analysis handoff has already been used or revoked")
            if handoff["expires_at"] <= now:
                raise ValueError("Analysis handoff has expired; prepare a new packet")
            if handoff["source_provider"] != source_provider:
                raise ValueError("Analysis handoff source no longer matches the conversation")
            effective_provider = str(handoff["destination_provider"])
            if effective_provider not in {"manual", "local"} and not confirm_local_storage:
                raise PermissionError("Confirm local storage of the external analysis response")
            if effective_provider == "manual" and not confirm_manual_authorship:
                raise PermissionError("Confirm that this is your own manually authored analysis")
            analysis_provider = effective_provider

        source_policy = connection.execute(
            "SELECT * FROM provider_policies WHERE workspace_id=? AND provider=? AND product='consumer_chat'",
            (workspace_id, source_provider),
        ).fetchone()
        if not source_policy or not source_policy["allow_derive"]:
            raise PermissionError("Semantic derivation is disabled for this source")
        if any(item["kind"] == "strategy_observation" for item in items) and not source_policy["allow_strategy_analysis"]:
            raise PermissionError("Strategy extraction is disabled for this source")

        if handoff_id and effective_provider not in {"manual", "local"}:
            if effective_provider != source_provider and not source_policy["allow_cross_provider_transfer"]:
                raise PermissionError("Cross-provider analysis is disabled for this source")
            for provider in {source_provider, effective_provider} - {"manual", "local"}:
                policy = connection.execute(
                    "SELECT policy_status FROM provider_policies WHERE workspace_id=? AND provider=? AND product='consumer_chat'",
                    (workspace_id, provider),
                ).fetchone()
                if not policy or policy["policy_status"] != "allowed_with_conditions":
                    raise PermissionError(
                        f"Provider policy review for {provider} is not marked allowed_with_conditions"
                    )

        if handoff_id and effective_provider not in {"manual", "local"}:
            # Consent and receipt are committed atomically with candidate persistence.
            connection.execute(
                """INSERT INTO provider_policies(
                    id,workspace_id,provider,product,policy_status,allow_store,allow_index,
                    allow_derive,allow_strategy_analysis,allow_cross_provider_transfer,
                    allow_model_training,notes,created_at,updated_at
                ) VALUES (?,?,?,'consumer_chat','unreviewed',1,0,0,0,0,0,?,?,?)
                ON CONFLICT(workspace_id,provider,product) DO UPDATE SET
                    allow_store=1,
                    notes=provider_policies.notes || ' User explicitly confirmed local storage of a returned analysis response.',
                    updated_at=excluded.updated_at""",
                (new_id(), workspace_id, effective_provider,
                 "User explicitly confirmed local storage of a returned analysis response.", now, now),
            )

        message_text_by_id = {
            row["id"]: row["content_text"] for row in connection.execute(
                "SELECT id,content_text FROM messages WHERE conversation_id=?", (conversation_id,)
            ).fetchall()
        }
        for item in items:
            source_ids = item["source_message_ids"]
            if not source_ids or any(source_id not in message_text_by_id for source_id in source_ids):
                raise ValueError("Every knowledge candidate must cite messages from this conversation")
            exact_span = item.get("exact_span")
            if exact_span and not any(exact_span in message_text_by_id[source_id] for source_id in source_ids):
                raise ValueError("An exact_span must occur verbatim in at least one cited source message")

        for item in items:
            item_id = new_id()
            connection.execute(
                """INSERT INTO knowledge_items(
                    id,workspace_id,kind,scope,canonical_text,description,status,
                    interpretation_class,support_level,extractor_name,extractor_version,
                    properties_json,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,'candidate',?,'unassessed',?,'0.1.0',?,?,?)""",
                (
                    item_id, workspace_id, item["kind"], item["scope"],
                    item["canonical_text"], item["description"], item["interpretation_class"],
                    "ollama_local" if analysis_provider == "local" else f"assisted:{effective_provider}",
                    json_compact({
                        "strategy_labels": item.get("strategy_labels", []),
                        "conversation_summary": summary,
                        "analysis_provider": effective_provider,
                        "attribution_basis": (
                            "internal_local_inference" if effective_provider == "local"
                            else "user_attested_handoff_destination" if handoff_id
                            else "user_attested_manual_authorship"
                        ),
                    }), now, now,
                ),
            )
            for source_id in item["source_message_ids"]:
                connection.execute(
                    """INSERT INTO knowledge_evidence(
                        id,knowledge_item_id,evidence_type,stance,source_artifact_id,
                        conversation_id,message_id,exact_span,note,created_at
                    ) VALUES (?,?,?, 'supports', ?,?,?,?,?,?)""",
                    (
                        new_id(), item_id,
                        "direct_quote" if item.get("exact_span") else "source_paraphrase",
                        conv["source_artifact_id"], conversation_id, source_id,
                        item.get("exact_span"), "User-mediated semantic analysis; review required.", now,
                    ),
                )
            created.append({"id": item_id, "status": "candidate", "kind": item["kind"]})

        if handoff_id:
            changed = connection.execute(
                """UPDATE analysis_handoffs SET status='consumed',consumed_at=?
                   WHERE id=? AND workspace_id=? AND conversation_id=? AND status='prepared' AND expires_at>?""",
                (now, handoff_id, workspace_id, conversation_id, now),
            ).rowcount
            if changed != 1:
                raise ValueError("Analysis handoff is no longer available")

        connection.execute(
            "INSERT INTO audit_events(id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (new_id(), workspace_id, "user", "knowledge.candidates_created", "conversation",
             conversation_id, json_compact({"count": len(created), "analysis_provider": effective_provider,
                                            "handoff_id": handoff_id}), now),
        )
    return created


def list_knowledge(database: Database, workspace_id: str, limit: int = 100) -> list[dict[str, Any]]:
    with closing(database.connect()) as connection:
        rows = connection.execute(
            """SELECT k.id,k.kind,k.scope,k.canonical_text,k.description,k.status,
                      k.interpretation_class,k.support_level,k.version,k.created_at,
                      COUNT(e.id) AS evidence_count
               FROM knowledge_items k LEFT JOIN knowledge_evidence e ON e.knowledge_item_id=k.id
               WHERE k.workspace_id=? GROUP BY k.id ORDER BY k.created_at DESC LIMIT ?""",
            (workspace_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def review_knowledge_item(
    database: Database,
    *,
    workspace_id: str,
    knowledge_id: str,
    decision: str,
    rationale: str,
) -> dict[str, Any]:
    transitions = {
        "confirm": ("user_confirmed", "user_confirmed", "confirm"),
        "reject": ("rejected", None, "reject"),
        "withdraw": ("withdrawn", None, "withdraw"),
    }
    if decision not in transitions:
        raise ValueError("Unsupported review decision")
    target_status, interpretation_class, feedback_type = transitions[decision]
    now = utc_now()
    review_id = new_id()
    with database.transaction() as connection:
        row = connection.execute(
            "SELECT * FROM knowledge_items WHERE id=? AND workspace_id=?",
            (knowledge_id, workspace_id),
        ).fetchone()
        if not row:
            raise LookupError("Knowledge item not found")
        if row["status"] not in {"candidate", "user_confirmed"}:
            raise ValueError(f"Cannot review an item in status {row['status']}")
        before = dict(row)
        new_version = int(row["version"]) + 1
        connection.execute(
            """INSERT INTO knowledge_reviews(
                id,knowledge_item_id,version_before,version_after,decision,previous_status,
                resulting_status,rationale,snapshot_json,created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (review_id, knowledge_id, row["version"], new_version, decision, row["status"],
             target_status, rationale, json_compact(before), now),
        )
        if interpretation_class:
            connection.execute(
                "UPDATE knowledge_items SET status=?,interpretation_class=?,version=?,updated_at=? WHERE id=?",
                (target_status, interpretation_class, new_version, now, knowledge_id),
            )
        else:
            connection.execute(
                "UPDATE knowledge_items SET status=?,version=?,updated_at=? WHERE id=?",
                (target_status, new_version, now, knowledge_id),
            )
        connection.execute(
            """INSERT INTO feedback_events(
                id,workspace_id,target_type,target_id,feedback_type,explicit,details,created_at
            ) VALUES (?,?, 'knowledge_item',?,?,1,?,?)""",
            (new_id(), workspace_id, knowledge_id, feedback_type, rationale, now),
        )
        connection.execute(
            "INSERT INTO audit_events(id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (new_id(), workspace_id, "user", f"knowledge.{decision}", "knowledge_item",
             knowledge_id, json_compact({"review_id": review_id, "version": new_version}), now),
        )
        return {
            "review_id": review_id,
            "knowledge_item_id": knowledge_id,
            "decision": decision,
            "status": target_status,
            "version": new_version,
        }


def get_knowledge_sources(database: Database, knowledge_id: str) -> list[dict[str, Any]]:
    with closing(database.connect()) as connection:
        rows = connection.execute(
            """SELECT e.id,e.evidence_type,e.stance,e.exact_span,e.note,
                      m.id AS message_id,m.sequence_no,m.role,m.content_text,
                      c.id AS conversation_id,c.title,c.provider
               FROM knowledge_evidence e
               LEFT JOIN messages m ON m.id=e.message_id
               LEFT JOIN conversations c ON c.id=e.conversation_id
               WHERE e.knowledge_item_id=? ORDER BY m.sequence_no""",
            (knowledge_id,),
        ).fetchall()
        return [dict(row) for row in rows]

def create_chatgpt_archive_import_job(
    database: Database,
    *,
    workspace_id: str,
    filename: str,
    storage_relpath: str,
    sha256: str,
    byte_size: int,
    entry_paths: list[str],
    parser_version: str = "0.3.0",
) -> tuple[str, str, bool]:
    """Create or find a resumable ChatGPT archive import.

    Returns (source_artifact_id, job_id, already_complete).
    """
    now = utc_now()
    initial_payload = {
        "entry_paths": entry_paths,
        "next_entry_index": 0,
        "conversation_count": 0,
        "message_count": 0,
        "warnings": [],
    }
    with database.transaction() as connection:
        existing = connection.execute(
            """SELECT id,parse_status,storage_relpath,parser_version FROM source_artifacts
               WHERE workspace_id=? AND sha256=?""",
            (workspace_id, sha256),
        ).fetchone()
        if existing:
            artifact_id = str(existing["id"])
            job = connection.execute(
                """SELECT id,payload_json,status FROM processing_jobs
                   WHERE workspace_id=? AND job_type='chatgpt_archive_import'
                     AND entity_id=? ORDER BY created_at DESC LIMIT 1""",
                (workspace_id, artifact_id),
            ).fetchone()
            if existing["parse_status"] == "complete":
                if job and job["status"] == "completed":
                    return artifact_id, str(job["id"]), True

            if job:
                payload = json.loads(job["payload_json"])
                if payload.get("entry_paths") != entry_paths:
                    raise ValueError("Stored import manifest does not match the source archive")

                if job["status"] == "completed":
                    # Repair a completed partial import only when the parser version changes.
                    # This avoids endless reprocessing for warnings the current parser cannot fix.
                    if str(existing["parser_version"] or "") == parser_version:
                        return artifact_id, str(job["id"]), True

                    counts = connection.execute(
                        """SELECT COUNT(DISTINCT c.id) AS conversations,COUNT(m.id) AS messages
                           FROM conversations c
                           LEFT JOIN messages m ON m.conversation_id=c.id
                           WHERE c.source_artifact_id=?""",
                        (artifact_id,),
                    ).fetchone()
                    repair_payload = dict(initial_payload)
                    repair_payload["conversation_count"] = int(counts["conversations"])
                    repair_payload["message_count"] = int(counts["messages"])
                    repair_payload["repair_pass"] = True
                    job_id = new_id()
                    connection.execute(
                        """INSERT INTO processing_jobs(
                            id,workspace_id,job_type,entity_id,status,progress,attempts,max_attempts,
                            payload_json,created_at,updated_at
                        ) VALUES (?,?, 'chatgpt_archive_import',?,'queued',0,0,10,?,?,?)""",
                        (job_id, workspace_id, artifact_id, json_compact(repair_payload), now, now),
                    )
                    connection.execute(
                        """UPDATE source_artifacts SET parser_version=?,parse_status='processing'
                           WHERE id=? AND workspace_id=?""",
                        (parser_version, artifact_id, workspace_id),
                    )
                    connection.execute(
                        """INSERT INTO audit_events(
                            id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
                        ) VALUES (?,?, 'user','archive_import.repair_started',
                                  'source_artifact',?,?,?)""",
                        (
                            new_id(), workspace_id, artifact_id,
                            json_compact({
                                "previous_parser_version": existing["parser_version"],
                                "parser_version": parser_version,
                                "existing_conversations": int(counts["conversations"]),
                                "existing_messages": int(counts["messages"]),
                            }),
                            now,
                        ),
                    )
                    return artifact_id, job_id, False

                return artifact_id, str(job["id"]), False

            job_id = new_id()
            connection.execute(
                """INSERT INTO processing_jobs(
                    id,workspace_id,job_type,entity_id,status,progress,attempts,max_attempts,
                    payload_json,created_at,updated_at
                ) VALUES (?,?, 'chatgpt_archive_import',?,'queued',0,0,10,?,?,?)""",
                (job_id, workspace_id, artifact_id, json_compact(initial_payload), now, now),
            )
            return artifact_id, job_id, False

        artifact_id = new_id()
        job_id = new_id()
        connection.execute(
            """INSERT INTO source_artifacts(
                id,workspace_id,provider,source_type,original_filename,storage_relpath,
                sha256,byte_size,mime_type,imported_at,parser_name,parser_version,
                parse_status,policy_status,retention_state,metadata_json
            ) VALUES (?,?, 'chatgpt','archive',?,?,?,?,?,?,?,?,'processing',
                      'unreviewed','retain',?)""",
            (
                artifact_id, workspace_id, filename, storage_relpath, sha256, byte_size,
                "application/zip", now, "chatgpt_export_batches", parser_version,
                json_compact({"conversation_files": entry_paths}),
            ),
        )
        connection.execute(
            """INSERT INTO processing_jobs(
                id,workspace_id,job_type,entity_id,status,progress,attempts,max_attempts,
                payload_json,created_at,updated_at
            ) VALUES (?,?, 'chatgpt_archive_import',?,'queued',0,0,10,?,?,?)""",
            (job_id, workspace_id, artifact_id, json_compact(initial_payload), now, now),
        )
        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?, 'user','archive_import.created','source_artifact',?,?,?)""",
            (
                new_id(), workspace_id, artifact_id,
                json_compact({"provider": "chatgpt", "conversation_files": len(entry_paths),
                              "byte_size": byte_size}),
                now,
            ),
        )
    return artifact_id, job_id, False


def get_chatgpt_archive_import_job(
    database: Database, *, workspace_id: str, job_id: str
) -> dict[str, Any] | None:
    with closing(database.connect()) as connection:
        row = connection.execute(
            """SELECT id,entity_id,status,progress,attempts,max_attempts,
                      error_code,error_message_safe,payload_json
               FROM processing_jobs
               WHERE id=? AND workspace_id=? AND job_type='chatgpt_archive_import'""",
            (job_id, workspace_id),
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        return result


def begin_chatgpt_archive_import_job(
    database: Database, *, workspace_id: str, job_id: str
) -> None:
    now = utc_now()
    with database.transaction() as connection:
        row = connection.execute(
            """SELECT status,attempts,max_attempts FROM processing_jobs
               WHERE id=? AND workspace_id=? AND job_type='chatgpt_archive_import'""",
            (job_id, workspace_id),
        ).fetchone()
        if not row:
            raise LookupError("Archive import job was not found")
        if row["status"] == "completed":
            return
        if int(row["attempts"]) >= int(row["max_attempts"]):
            raise RuntimeError("Archive import reached its retry limit")
        connection.execute(
            """UPDATE processing_jobs
               SET status='running',attempts=attempts+1,started_at=COALESCE(started_at,?),
                   updated_at=?,error_code=NULL,error_message_safe=NULL
               WHERE id=? AND workspace_id=?""",
            (now, now, job_id, workspace_id),
        )


def persist_chatgpt_archive_batch(
    database: Database,
    *,
    workspace_id: str,
    artifact_id: str,
    job_id: str,
    expected_entry_index: int,
    entry_count: int,
    entry_path: str,
    conversations: list[CanonicalConversation],
    parser_warnings: list[str],
) -> bool:
    """Persist one JSON batch and advance its resume cursor atomically.

    Returns False when another worker has already advanced this job beyond the
    supplied batch. A crash cannot commit the rows without committing the cursor.
    """
    now = utc_now()
    with database.transaction() as connection:
        job = connection.execute(
            """SELECT payload_json,status FROM processing_jobs
               WHERE id=? AND workspace_id=? AND entity_id=?
                 AND job_type='chatgpt_archive_import'""",
            (job_id, workspace_id, artifact_id),
        ).fetchone()
        if not job:
            raise LookupError("Archive import job was not found")
        payload = json.loads(job["payload_json"])
        current_index = int(payload.get("next_entry_index", 0))
        if current_index > expected_entry_index:
            return False
        if current_index < expected_entry_index:
            raise RuntimeError("Archive import resume cursor moved unexpectedly")
        if job["status"] not in {"running", "queued"}:
            raise RuntimeError("Archive import job is not in a runnable state")

        inserted_conversations = 0
        inserted_messages = 0
        for conversation in conversations:
            provider_conversation_id = conversation.provider_conversation_id
            if provider_conversation_id is not None:
                exists = connection.execute(
                    """SELECT 1 FROM conversations
                       WHERE source_artifact_id=? AND provider_conversation_id=?""",
                    (artifact_id, provider_conversation_id),
                ).fetchone()
                if exists:
                    if not payload.get("repair_pass"):
                        payload.setdefault("warnings", []).append(
                            f"Duplicate conversation ID skipped in {entry_path}."
                        )
                    continue

            conversation_id = new_id()
            content_hash = hashlib.sha256(
                "\n".join(message.content_text for message in conversation.messages).encode("utf-8")
            ).hexdigest()
            connection.execute(
                """INSERT INTO conversations(
                    id,workspace_id,source_artifact_id,provider,provider_conversation_id,
                    title,started_at,ended_at,imported_at,content_hash,metadata_json
                ) VALUES (?,?,?,'chatgpt',?,?,?,?,?,?,?)""",
                (
                    conversation_id, workspace_id, artifact_id, provider_conversation_id,
                    conversation.title,
                    conversation.started_at.isoformat() if conversation.started_at else None,
                    conversation.ended_at.isoformat() if conversation.ended_at else None,
                    now, content_hash, json_compact(conversation.metadata),
                ),
            )

            message_id_by_node: dict[str, str] = {}
            message_ids_by_provider: dict[str, list[str]] = {}
            deferred_parents: list[tuple[str, str | None, str | None]] = []
            for message in conversation.messages:
                message_id = new_id()
                provider_message_id = message.provider_message_id or message_id
                metadata = dict(message.metadata)
                node_id = metadata.get("node_id")
                parent_node_id = metadata.get("parent_node_id")
                if node_id is not None:
                    message_id_by_node[str(node_id)] = message_id
                message_ids_by_provider.setdefault(provider_message_id, []).append(message_id)
                content_hash_message = hashlib.sha256(
                    message.content_text.encode("utf-8")
                ).hexdigest()
                connection.execute(
                    """INSERT INTO messages(
                        id,conversation_id,provider_message_id,parent_message_id,sequence_no,
                        role,author_label,model_label,created_at,content_text,content_hash,
                        modality,metadata_json
                    ) VALUES (?,?,?,NULL,?,?,?,?,?,?,?,?,?)""",
                    (
                        message_id, conversation_id, provider_message_id, message.sequence_no,
                        message.role, message.author_label, message.model_label,
                        message.created_at.isoformat() if message.created_at else None,
                        message.content_text, content_hash_message, message.modality,
                        json_compact(metadata),
                    ),
                )
                if parent_node_id is not None or message.parent_provider_message_id:
                    deferred_parents.append((
                        message_id,
                        str(parent_node_id) if parent_node_id is not None else None,
                        message.parent_provider_message_id,
                    ))
                inserted_messages += 1

            for child_id, parent_node_id, parent_provider_id in deferred_parents:
                parent_id: str | None = None
                if parent_node_id is not None:
                    parent_id = message_id_by_node.get(parent_node_id)
                elif parent_provider_id:
                    candidates = message_ids_by_provider.get(parent_provider_id, [])
                    if len(candidates) == 1:
                        parent_id = candidates[0]
                if parent_id and parent_id != child_id:
                    connection.execute(
                        "UPDATE messages SET parent_message_id=? WHERE id=?",
                        (parent_id, child_id),
                    )
            inserted_conversations += 1

        payload["next_entry_index"] = expected_entry_index + 1
        payload["conversation_count"] = int(payload.get("conversation_count", 0)) + inserted_conversations
        payload["message_count"] = int(payload.get("message_count", 0)) + inserted_messages
        if parser_warnings:
            payload.setdefault("warnings", []).extend(
                f"{entry_path}: {warning}" for warning in parser_warnings
            )
        completed = payload["next_entry_index"] >= entry_count
        progress = payload["next_entry_index"] / max(entry_count, 1)
        connection.execute(
            """UPDATE processing_jobs
               SET payload_json=?,progress=?,status=?,updated_at=?,completed_at=?
               WHERE id=? AND workspace_id=?""",
            (
                json_compact(payload), progress, "completed" if completed else "running",
                now, now if completed else None, job_id, workspace_id,
            ),
        )
        if completed:
            parse_status = "partial" if payload.get("warnings") else "complete"
            connection.execute(
                """UPDATE source_artifacts SET parse_status=?,metadata_json=?
                   WHERE id=? AND workspace_id=?""",
                (
                    parse_status,
                    json_compact({
                        "conversation_files": payload.get("entry_paths", []),
                        "warnings": payload.get("warnings", []),
                        "conversation_count": payload["conversation_count"],
                        "message_count": payload["message_count"],
                    }),
                    artifact_id, workspace_id,
                ),
            )
        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?, 'user','archive_import.batch_committed','source_artifact',?,?,?)""",
            (
                new_id(), workspace_id, artifact_id,
                json_compact({
                    "entry": entry_path, "entry_index": expected_entry_index,
                    "conversations": inserted_conversations, "messages": inserted_messages,
                    "progress": progress,
                }),
                now,
            ),
        )
        return True


def fail_chatgpt_archive_import_job(
    database: Database,
    *,
    workspace_id: str,
    artifact_id: str,
    job_id: str,
    error_code: str,
    safe_message: str,
) -> None:
    now = utc_now()
    with database.transaction() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS count FROM conversations WHERE source_artifact_id=?",
            (artifact_id,),
        ).fetchone()
        parse_status = "partial" if row and int(row["count"]) else "failed"
        connection.execute(
            """UPDATE processing_jobs
               SET status='failed',error_code=?,error_message_safe=?,updated_at=?
               WHERE id=? AND workspace_id=?""",
            (error_code[:80], safe_message[:500], now, job_id, workspace_id),
        )
        connection.execute(
            "UPDATE source_artifacts SET parse_status=? WHERE id=? AND workspace_id=?",
            (parse_status, artifact_id, workspace_id),
        )


def get_chatgpt_archive_source(
    database: Database, *, workspace_id: str, source_artifact_id: str
) -> dict[str, Any] | None:
    """Load a retained ChatGPT archive source within the selected workspace."""
    with closing(database.connect()) as connection:
        row = connection.execute(
            """SELECT id,workspace_id,provider,source_type,storage_relpath,sha256,
                      byte_size,parse_status,metadata_json
               FROM source_artifacts
               WHERE id=? AND workspace_id=?""",
            (source_artifact_id, workspace_id),
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["metadata"] = json.loads(result.pop("metadata_json"))
        return result


def persist_chatgpt_attachment_catalog(
    database: Database,
    *,
    workspace_id: str,
    source_artifact_id: str,
    assets: list[dict[str, Any]],
    library_records: list[dict[str, Any]],
    catalog_version: str,
) -> dict[str, int]:
    """Atomically upsert physical assets and source-provided library metadata."""
    now = utc_now()
    with database.transaction() as connection:
        source = connection.execute(
            """SELECT provider,source_type,metadata_json FROM source_artifacts
               WHERE id=? AND workspace_id=?""",
            (source_artifact_id, workspace_id),
        ).fetchone()
        if not source:
            raise LookupError("ChatGPT source artifact was not found in this workspace")
        if source["provider"] != "chatgpt" or source["source_type"] != "archive":
            raise ValueError("Attachment cataloguing requires a ChatGPT archive source")

        asset_ids_by_path: dict[str, str] = {}
        for asset in assets:
            existing = connection.execute(
                """SELECT id FROM attachment_assets
                   WHERE source_artifact_id=? AND archive_path=?""",
                (source_artifact_id, asset["archive_path"]),
            ).fetchone()
            asset_id = str(existing["id"]) if existing else new_id()
            connection.execute(
                """INSERT INTO attachment_assets(
                    id,workspace_id,source_artifact_id,archive_path,asset_key,original_name,
                    extension,byte_size,sha256,zip_crc32,catalog_version,catalogued_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source_artifact_id,archive_path) DO UPDATE SET
                    asset_key=excluded.asset_key,
                    original_name=excluded.original_name,
                    extension=excluded.extension,
                    byte_size=excluded.byte_size,
                    sha256=excluded.sha256,
                    zip_crc32=excluded.zip_crc32,
                    catalog_version=excluded.catalog_version,
                    catalogued_at=excluded.catalogued_at""",
                (
                    asset_id, workspace_id, source_artifact_id, asset["archive_path"],
                    asset["asset_key"], asset.get("original_name"), asset["extension"],
                    asset["byte_size"], asset["sha256"], asset["zip_crc32"],
                    catalog_version, now,
                ),
            )
            saved = connection.execute(
                """SELECT id FROM attachment_assets
                   WHERE source_artifact_id=? AND archive_path=?""",
                (source_artifact_id, asset["archive_path"]),
            ).fetchone()
            asset_ids_by_path[asset["archive_path"]] = str(saved["id"])

        for record in library_records:
            record_index = int(record["record_index"])
            existing = connection.execute(
                """SELECT id FROM attachment_metadata
                   WHERE source_artifact_id=? AND record_index=?""",
                (source_artifact_id, record_index),
            ).fetchone()
            metadata_id = str(existing["id"]) if existing else new_id()
            asset_path = record.get("asset_archive_path")
            asset_id = asset_ids_by_path.get(str(asset_path)) if asset_path else None
            connection.execute(
                """INSERT INTO attachment_metadata(
                    id,workspace_id,source_artifact_id,record_index,asset_id,
                    provider_file_id,file_name,file_extension,origination_thread_id,
                    origination_message_id,library_artifact_type,content_backing_kind,
                    is_visible,asset_match_status,metadata_json,catalogued_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source_artifact_id,record_index) DO UPDATE SET
                    asset_id=excluded.asset_id,
                    provider_file_id=excluded.provider_file_id,
                    file_name=excluded.file_name,
                    file_extension=excluded.file_extension,
                    origination_thread_id=excluded.origination_thread_id,
                    origination_message_id=excluded.origination_message_id,
                    library_artifact_type=excluded.library_artifact_type,
                    content_backing_kind=excluded.content_backing_kind,
                    is_visible=excluded.is_visible,
                    asset_match_status=excluded.asset_match_status,
                    metadata_json=excluded.metadata_json,
                    catalogued_at=excluded.catalogued_at""",
                (
                    metadata_id, workspace_id, source_artifact_id, record_index, asset_id,
                    record.get("provider_file_id"), record.get("file_name"),
                    record.get("file_extension"), record.get("origination_thread_id"),
                    record.get("origination_message_id"), record.get("library_artifact_type"),
                    record.get("content_backing_kind"), record.get("is_visible"),
                    record["asset_match_status"], json_compact(record.get("metadata", {})), now,
                ),
            )

        asset_count = int(connection.execute(
            "SELECT COUNT(*) FROM attachment_assets WHERE source_artifact_id=?",
            (source_artifact_id,),
        ).fetchone()[0])
        metadata_counts = connection.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN asset_match_status='matched' THEN 1 ELSE 0 END) AS matched,
                      SUM(CASE WHEN asset_match_status='unmatched' THEN 1 ELSE 0 END) AS unmatched,
                      SUM(CASE WHEN asset_match_status='ambiguous' THEN 1 ELSE 0 END) AS ambiguous
               FROM attachment_metadata WHERE source_artifact_id=?""",
            (source_artifact_id,),
        ).fetchone()
        duplicate_groups = int(connection.execute(
            """SELECT COUNT(*) FROM (
                   SELECT sha256,byte_size FROM attachment_assets
                   WHERE source_artifact_id=?
                   GROUP BY sha256,byte_size HAVING COUNT(*) > 1
               )""",
            (source_artifact_id,),
        ).fetchone()[0])

        source_metadata = json.loads(source["metadata_json"])
        source_metadata["attachment_catalog"] = {
            "catalog_version": catalog_version,
            "asset_count": asset_count,
            "library_record_count": int(metadata_counts["total"] or 0),
            "matched_library_records": int(metadata_counts["matched"] or 0),
            "unmatched_library_records": int(metadata_counts["unmatched"] or 0),
            "ambiguous_library_records": int(metadata_counts["ambiguous"] or 0),
            "duplicate_content_groups": duplicate_groups,
            "catalogued_at": now,
        }
        connection.execute(
            """UPDATE source_artifacts SET metadata_json=?
               WHERE id=? AND workspace_id=?""",
            (json_compact(source_metadata), source_artifact_id, workspace_id),
        )
        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?, 'user','archive_import.attachments_catalogued',
                      'source_artifact',?,?,?)""",
            (
                new_id(), workspace_id, source_artifact_id,
                json_compact({
                    "asset_count": asset_count,
                    "library_record_count": int(metadata_counts["total"] or 0),
                    "matched_library_records": int(metadata_counts["matched"] or 0),
                    "unmatched_library_records": int(metadata_counts["unmatched"] or 0),
                    "ambiguous_library_records": int(metadata_counts["ambiguous"] or 0),
                    "duplicate_content_groups": duplicate_groups,
                    "catalog_version": catalog_version,
                }),
                now,
            ),
        )
        return {
            "asset_count": asset_count,
            "library_record_count": int(metadata_counts["total"] or 0),
            "matched_library_records": int(metadata_counts["matched"] or 0),
            "unmatched_library_records": int(metadata_counts["unmatched"] or 0),
            "ambiguous_library_records": int(metadata_counts["ambiguous"] or 0),
            "duplicate_content_groups": duplicate_groups,
        }


def get_chatgpt_attachment_relationship_indexes(
    database: Database, *, workspace_id: str, source_artifact_id: str
) -> dict[str, list[dict[str, Any]]]:
    """Load catalogued assets, library metadata, conversations and messages for linking."""
    with closing(database.connect()) as connection:
        assets = connection.execute(
            """SELECT id,archive_path,asset_key,original_name,extension,sha256,byte_size
               FROM attachment_assets
               WHERE workspace_id=? AND source_artifact_id=?
               ORDER BY archive_path""",
            (workspace_id, source_artifact_id),
        ).fetchall()
        metadata = connection.execute(
            """SELECT id,record_index,asset_id,provider_file_id,file_name,
                      origination_thread_id,origination_message_id,asset_match_status
               FROM attachment_metadata
               WHERE workspace_id=? AND source_artifact_id=?
               ORDER BY record_index""",
            (workspace_id, source_artifact_id),
        ).fetchall()
        conversations = connection.execute(
            """SELECT id,provider_conversation_id
               FROM conversations
               WHERE workspace_id=? AND source_artifact_id=?
               ORDER BY id""",
            (workspace_id, source_artifact_id),
        ).fetchall()
        messages = connection.execute(
            """SELECT m.id,m.conversation_id,m.provider_message_id,m.metadata_json
               FROM messages m
               JOIN conversations c ON c.id=m.conversation_id
               WHERE c.workspace_id=? AND c.source_artifact_id=?
               ORDER BY c.id,m.sequence_no""",
            (workspace_id, source_artifact_id),
        ).fetchall()
        return {
            "assets": [dict(row) for row in assets],
            "metadata": [dict(row) for row in metadata],
            "conversations": [dict(row) for row in conversations],
            "messages": [
                {
                    "id": str(row["id"]),
                    "conversation_id": str(row["conversation_id"]),
                    "provider_message_id": row["provider_message_id"],
                    "metadata": json.loads(row["metadata_json"]),
                }
                for row in messages
            ],
        }


def persist_chatgpt_attachment_references(
    database: Database,
    *,
    workspace_id: str,
    source_artifact_id: str,
    references: list[dict[str, Any]],
    resolver_version: str,
) -> dict[str, int]:
    """Atomically replace stale resolver versions and upsert evidence-backed links."""
    now = utc_now()
    with database.transaction() as connection:
        source = connection.execute(
            """SELECT provider,source_type,metadata_json FROM source_artifacts
               WHERE id=? AND workspace_id=?""",
            (source_artifact_id, workspace_id),
        ).fetchone()
        if not source:
            raise LookupError("ChatGPT source artifact was not found in this workspace")
        if source["provider"] != "chatgpt" or source["source_type"] != "archive":
            raise ValueError("Attachment references require a ChatGPT archive source")

        connection.execute(
            """DELETE FROM attachment_references
               WHERE source_artifact_id=? AND resolver_version<>?""",
            (source_artifact_id, resolver_version),
        )
        for reference in references:
            connection.execute(
                """INSERT INTO attachment_references(
                    id,workspace_id,source_artifact_id,reference_key,reference_type,
                    asset_id,metadata_id,conversation_id,message_id,
                    provider_conversation_id,provider_message_id,archive_entry_path,
                    raw_reference,normalized_asset_key,asset_resolution_status,
                    message_resolution_status,resolver_version,evidence_json,created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source_artifact_id,reference_key) DO UPDATE SET
                    reference_type=excluded.reference_type,
                    asset_id=excluded.asset_id,
                    metadata_id=excluded.metadata_id,
                    conversation_id=excluded.conversation_id,
                    message_id=excluded.message_id,
                    provider_conversation_id=excluded.provider_conversation_id,
                    provider_message_id=excluded.provider_message_id,
                    archive_entry_path=excluded.archive_entry_path,
                    raw_reference=excluded.raw_reference,
                    normalized_asset_key=excluded.normalized_asset_key,
                    asset_resolution_status=excluded.asset_resolution_status,
                    message_resolution_status=excluded.message_resolution_status,
                    resolver_version=excluded.resolver_version,
                    evidence_json=excluded.evidence_json,
                    created_at=excluded.created_at""",
                (
                    new_id(), workspace_id, source_artifact_id, reference["reference_key"],
                    reference["reference_type"], reference.get("asset_id"),
                    reference.get("metadata_id"), reference.get("conversation_id"),
                    reference.get("message_id"), reference.get("provider_conversation_id"),
                    reference.get("provider_message_id"), reference.get("archive_entry_path"),
                    reference.get("raw_reference", ""), reference.get("normalized_asset_key"),
                    reference["asset_resolution_status"], reference["message_resolution_status"],
                    resolver_version, json_compact(reference.get("evidence", {})), now,
                ),
            )

        counts = connection.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN reference_type='message_pointer' THEN 1 ELSE 0 END) AS message_pointers,
                      SUM(CASE WHEN reference_type='library_origin' THEN 1 ELSE 0 END) AS library_origins,
                      SUM(CASE WHEN asset_resolution_status='resolved' THEN 1 ELSE 0 END) AS assets_resolved,
                      SUM(CASE WHEN asset_resolution_status='asset_not_found' THEN 1 ELSE 0 END) AS assets_not_found,
                      SUM(CASE WHEN asset_resolution_status='asset_ambiguous' THEN 1 ELSE 0 END) AS assets_ambiguous,
                      SUM(CASE WHEN message_resolution_status='resolved' THEN 1 ELSE 0 END) AS messages_resolved,
                      SUM(CASE WHEN message_resolution_status='conversation_only' THEN 1 ELSE 0 END) AS conversations_only,
                      SUM(CASE WHEN message_resolution_status='conversation_not_found' THEN 1 ELSE 0 END) AS conversations_not_found,
                      SUM(CASE WHEN message_resolution_status='conversation_ambiguous' THEN 1 ELSE 0 END) AS conversations_ambiguous,
                      SUM(CASE WHEN message_resolution_status='message_not_found' THEN 1 ELSE 0 END) AS messages_not_found,
                      SUM(CASE WHEN message_resolution_status='message_ambiguous' THEN 1 ELSE 0 END) AS messages_ambiguous
               FROM attachment_references WHERE source_artifact_id=?""",
            (source_artifact_id,),
        ).fetchone()
        result = {key: int(counts[key] or 0) for key in counts.keys()}

        source_metadata = json.loads(source["metadata_json"])
        source_metadata["attachment_relationships"] = {
            "resolver_version": resolver_version,
            **result,
            "resolved_at": now,
        }
        connection.execute(
            """UPDATE source_artifacts SET metadata_json=?
               WHERE id=? AND workspace_id=?""",
            (json_compact(source_metadata), source_artifact_id, workspace_id),
        )
        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?, 'user','archive_import.attachment_relationships_resolved',
                      'source_artifact',?,?,?)""",
            (
                new_id(), workspace_id, source_artifact_id,
                json_compact({"resolver_version": resolver_version, **result}),
                now,
            ),
        )
        return result


def get_chatgpt_attachment_extraction_inputs(
    database: Database,
    *,
    workspace_id: str,
    source_artifact_id: str,
    extractor_name: str,
    extractor_version: str,
) -> dict[str, Any]:
    """Load catalog assets, possible file types, prior links and reusable extractions."""
    with closing(database.connect()) as connection:
        source_row = connection.execute(
            """SELECT id,provider,source_type,storage_relpath,sha256,parse_status,metadata_json
               FROM source_artifacts WHERE id=? AND workspace_id=?""",
            (source_artifact_id, workspace_id),
        ).fetchone()
        if not source_row:
            raise LookupError("ChatGPT source artifact was not found in this workspace")
        source = dict(source_row)
        source["metadata"] = json.loads(source.pop("metadata_json"))
        if source["provider"] != "chatgpt" or source["source_type"] != "archive":
            raise ValueError("Attachment extraction requires a ChatGPT archive source")
        if source["parse_status"] not in {"complete", "partial"}:
            raise ValueError("The source conversation import must complete before extraction")
        if not source["metadata"].get("attachment_catalog"):
            raise ValueError("The attachment catalog is missing; catalogue attachments first")

        policy = connection.execute(
            """SELECT allow_store FROM provider_policies
               WHERE workspace_id=? AND provider='chatgpt' AND product='consumer_chat'""",
            (workspace_id,),
        ).fetchone()
        if not policy or not bool(policy["allow_store"]):
            raise PermissionError("Local storage is not currently permitted for this ChatGPT source")

        assets = connection.execute(
            """SELECT id,archive_path,asset_key,original_name,extension,byte_size,sha256,zip_crc32
               FROM attachment_assets
               WHERE workspace_id=? AND source_artifact_id=?
               ORDER BY archive_path""",
            (workspace_id, source_artifact_id),
        ).fetchall()
        metadata_rows = connection.execute(
            """SELECT asset_id,file_extension FROM attachment_metadata
               WHERE workspace_id=? AND source_artifact_id=? AND asset_id IS NOT NULL""",
            (workspace_id, source_artifact_id),
        ).fetchall()

        asset_ids = [str(row["id"]) for row in assets]
        if asset_ids:
            placeholders = ",".join("?" for _ in asset_ids)
            existing_rows = connection.execute(
                f"""SELECT link.asset_id,link.extraction_id,ex.extraction_status,
                           ex.effective_extension,ex.character_count,ex.is_truncated
                    FROM attachment_asset_extractions link
                    JOIN attachment_extractions ex ON ex.id=link.extraction_id
                    WHERE link.source_artifact_id=? AND link.extractor_version=?
                      AND link.asset_id IN ({placeholders})""",
                (source_artifact_id, extractor_version, *asset_ids),
            ).fetchall()
            hashes = list({str(row["sha256"]) for row in assets})
            hash_placeholders = ",".join("?" for _ in hashes)
            cache_rows = connection.execute(
                f"""SELECT id,sha256,effective_extension,extraction_status,
                           character_count,is_truncated
                    FROM attachment_extractions
                    WHERE workspace_id=? AND extractor_name=? AND extractor_version=?
                      AND sha256 IN ({hash_placeholders})""",
                (workspace_id, extractor_name, extractor_version, *hashes),
            ).fetchall() if hashes else []
        else:
            existing_rows = []
            cache_rows = []

        return {
            "source": source,
            "assets": [dict(row) for row in assets],
            "metadata_extensions": [
                {"asset_id": str(row["asset_id"]), "file_extension": row["file_extension"]}
                for row in metadata_rows
            ],
            "existing_links": [dict(row) for row in existing_rows],
            "cached_extractions": [dict(row) for row in cache_rows],
        }


def persist_chatgpt_attachment_extraction(
    database: Database,
    *,
    workspace_id: str,
    source_artifact_id: str,
    asset_id: str,
    sha256: str,
    effective_extension: str,
    extractor_name: str,
    extractor_version: str,
    extraction_status: str,
    extracted_text: str,
    text_sha256: str | None,
    character_count: int,
    is_truncated: bool,
    error_code: str | None,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Save or reuse one content extraction, then link it to the physical source asset."""
    now = utc_now()
    with database.transaction() as connection:
        asset = connection.execute(
            """SELECT id,sha256 FROM attachment_assets
               WHERE id=? AND workspace_id=? AND source_artifact_id=?""",
            (asset_id, workspace_id, source_artifact_id),
        ).fetchone()
        if not asset:
            raise LookupError("Attachment asset was not found in the selected source")
        if str(asset["sha256"]) != sha256:
            raise ValueError("Attachment SHA-256 does not match its catalog record")
        source = connection.execute(
            """SELECT provider,source_type FROM source_artifacts
               WHERE id=? AND workspace_id=?""",
            (source_artifact_id, workspace_id),
        ).fetchone()
        if not source or source["provider"] != "chatgpt" or source["source_type"] != "archive":
            raise ValueError("Attachment extraction requires a ChatGPT archive source")
        policy = connection.execute(
            """SELECT allow_store FROM provider_policies
               WHERE workspace_id=? AND provider='chatgpt' AND product='consumer_chat'""",
            (workspace_id,),
        ).fetchone()
        if not policy or not bool(policy["allow_store"]):
            raise PermissionError("Local storage permission was revoked during attachment extraction")

        extraction = connection.execute(
            """SELECT id FROM attachment_extractions
               WHERE workspace_id=? AND sha256=? AND effective_extension=?
                 AND extractor_name=? AND extractor_version=?""",
            (workspace_id, sha256, effective_extension, extractor_name, extractor_version),
        ).fetchone()
        reused = extraction is not None
        if reused:
            extraction_id = str(extraction["id"])
        else:
            extraction_id = new_id()
            connection.execute(
                """INSERT INTO attachment_extractions(
                    id,workspace_id,sha256,effective_extension,extractor_name,extractor_version,
                    extraction_status,extracted_text,text_sha256,character_count,is_truncated,
                    error_code,metadata_json,extracted_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    extraction_id, workspace_id, sha256, effective_extension, extractor_name,
                    extractor_version, extraction_status, extracted_text, text_sha256,
                    character_count, int(is_truncated), error_code,
                    json_compact(metadata), now,
                ),
            )

        connection.execute(
            """INSERT INTO attachment_asset_extractions(
                id,workspace_id,source_artifact_id,asset_id,extraction_id,
                extractor_version,effective_extension,linked_at
            ) VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(source_artifact_id,asset_id,extractor_version) DO UPDATE SET
                extraction_id=excluded.extraction_id,
                effective_extension=excluded.effective_extension,
                linked_at=excluded.linked_at""",
            (
                new_id(), workspace_id, source_artifact_id, asset_id, extraction_id,
                extractor_version, effective_extension, now,
            ),
        )
        return {"extraction_id": extraction_id, "reused": reused}


def finalize_chatgpt_attachment_extraction(
    database: Database,
    *,
    workspace_id: str,
    source_artifact_id: str,
    extractor_name: str,
    extractor_version: str,
) -> dict[str, int]:
    """Record the current extraction-version summary after all assets have a result."""
    now = utc_now()
    with database.transaction() as connection:
        source = connection.execute(
            """SELECT metadata_json FROM source_artifacts
               WHERE id=? AND workspace_id=? AND provider='chatgpt' AND source_type='archive'""",
            (source_artifact_id, workspace_id),
        ).fetchone()
        if not source:
            raise LookupError("ChatGPT source artifact was not found in this workspace")
        policy = connection.execute(
            """SELECT allow_store FROM provider_policies
               WHERE workspace_id=? AND provider='chatgpt' AND product='consumer_chat'""",
            (workspace_id,),
        ).fetchone()
        if not policy or not bool(policy["allow_store"]):
            raise PermissionError("Local storage permission was revoked before extraction finalization")
        rows = connection.execute(
            """SELECT ex.extraction_status,COUNT(*) AS asset_count,
                      COUNT(DISTINCT ex.id) AS distinct_extractions
               FROM attachment_asset_extractions link
               JOIN attachment_extractions ex ON ex.id=link.extraction_id
               WHERE link.source_artifact_id=? AND link.extractor_version=?
               GROUP BY ex.extraction_status""",
            (source_artifact_id, extractor_version),
        ).fetchall()
        counts: dict[str, int] = {
            "asset_count": 0,
            "distinct_extractions": 0,
            "extracted": 0,
            "truncated": 0,
            "empty": 0,
            "unsupported_type": 0,
            "ambiguous_type": 0,
            "too_large": 0,
            "too_many_pages": 0,
            "encrypted": 0,
            "unsupported_encoding": 0,
            "parser_unavailable": 0,
            "corrupt": 0,
            "failed": 0,
        }
        for row in rows:
            status = str(row["extraction_status"])
            counts["asset_count"] += int(row["asset_count"])
            counts[status] = int(row["asset_count"])

        distinct_row = connection.execute(
            """SELECT COUNT(DISTINCT ex.id) AS count
               FROM attachment_asset_extractions link
               JOIN attachment_extractions ex ON ex.id=link.extraction_id
               WHERE link.source_artifact_id=? AND link.extractor_version=?""",
            (source_artifact_id, extractor_version),
        ).fetchone()
        counts["distinct_extractions"] = int(distinct_row["count"] or 0)

        metadata = json.loads(source["metadata_json"])
        metadata["attachment_extraction"] = {
            "extractor_name": extractor_name,
            "extractor_version": extractor_version,
            **counts,
            "completed_at": now,
        }
        connection.execute(
            """UPDATE source_artifacts SET metadata_json=?
               WHERE id=? AND workspace_id=?""",
            (json_compact(metadata), source_artifact_id, workspace_id),
        )
        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?, 'user','archive_import.attachment_text_extracted',
                      'source_artifact',?,?,?)""",
            (
                new_id(), workspace_id, source_artifact_id,
                json_compact({
                    "extractor_name": extractor_name,
                    "extractor_version": extractor_version,
                    **counts,
                }),
                now,
            ),
        )
        return counts


def search_attachments(
    database: Database,
    workspace_id: str,
    query: str,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Search extracted attachment text only when attachment indexing is permitted."""
    import re

    terms = re.findall(r"[\w-]{2,80}", query, flags=re.UNICODE)[:12]
    if not terms:
        return []
    fts_query = " AND ".join(f'"{term.replace(chr(34), "")}"' for term in terms)
    with closing(database.connect()) as connection:
        rows = connection.execute(
            """SELECT a.id AS asset_id,a.source_artifact_id,
                      s.original_filename AS source_filename,
                      attachments_fts.original_name AS file_name,
                      attachments_fts.extension AS file_extension,
                      a.archive_path,a.byte_size,
                      substr(attachments_fts.content_text,1,360) AS excerpt,
                      bm25(attachments_fts) AS rank
               FROM attachments_fts
               JOIN attachment_assets a ON a.id=attachments_fts.asset_id
               JOIN source_artifacts s ON s.id=a.source_artifact_id
               JOIN provider_policies p
                 ON p.workspace_id=s.workspace_id AND p.provider=s.provider
               WHERE attachments_fts MATCH ?
                 AND s.workspace_id=?
                 AND s.provider='chatgpt'
                 AND s.retention_state!='deleted'
                 AND p.product='consumer_chat'
                 AND p.allow_attachment_index=1
               ORDER BY rank LIMIT ?""",
            (fts_query, workspace_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def get_attachment_detail(
    database: Database,
    workspace_id: str,
    asset_id: str,
) -> dict[str, Any] | None:
    """Return one attachment's source, extraction and relationship provenance."""
    with closing(database.connect()) as connection:
        asset_row = connection.execute(
            """SELECT a.id AS asset_id,a.source_artifact_id,a.archive_path,a.asset_key,
                      a.original_name,a.extension,a.byte_size,a.sha256,a.zip_crc32,
                      a.catalog_version,a.catalogued_at,
                      s.original_filename AS source_filename,s.imported_at AS source_imported_at,
                      s.parse_status AS source_parse_status,s.retention_state
               FROM attachment_assets a
               JOIN source_artifacts s ON s.id=a.source_artifact_id
               WHERE a.id=? AND a.workspace_id=? AND s.workspace_id=?
                 AND s.retention_state!='deleted'""",
            (asset_id, workspace_id, workspace_id),
        ).fetchone()
        if not asset_row:
            return None
        asset = dict(asset_row)

        metadata_rows = connection.execute(
            """SELECT id,record_index,provider_file_id,file_name,file_extension,
                      origination_thread_id,origination_message_id,library_artifact_type,
                      content_backing_kind,is_visible,asset_match_status,metadata_json
               FROM attachment_metadata
               WHERE asset_id=? AND workspace_id=?
               ORDER BY record_index""",
            (asset_id, workspace_id),
        ).fetchall()
        library_records = []
        for row in metadata_rows:
            item = dict(row)
            item["metadata"] = json.loads(item.pop("metadata_json"))
            library_records.append(item)

        reference_rows = connection.execute(
            """SELECT r.id,r.reference_type,r.raw_reference,r.normalized_asset_key,
                      r.archive_entry_path,r.asset_resolution_status,r.message_resolution_status,
                      r.provider_conversation_id,r.provider_message_id,r.conversation_id,
                      r.message_id,r.evidence_json,
                      c.title AS conversation_title,
                      m.role AS message_role,m.sequence_no AS message_sequence_no,
                      m.created_at AS message_created_at,
                      substr(m.content_text,1,600) AS message_excerpt
               FROM attachment_references r
               LEFT JOIN conversations c
                 ON c.id=r.conversation_id AND c.workspace_id=r.workspace_id
               LEFT JOIN messages m
                 ON m.id=r.message_id AND m.conversation_id=c.id
               WHERE r.asset_id=? AND r.workspace_id=? AND r.source_artifact_id=?
               ORDER BY r.reference_type,r.created_at,r.id""",
            (asset_id, workspace_id, asset["source_artifact_id"]),
        ).fetchall()
        references = []
        for row in reference_rows:
            item = dict(row)
            item["evidence"] = json.loads(item.pop("evidence_json"))
            references.append(item)

        extraction_row = connection.execute(
            """SELECT e.id AS extraction_id,e.extraction_status,e.effective_extension,
                      e.extractor_name,e.extractor_version,e.extracted_text,e.text_sha256,
                      e.character_count,e.is_truncated,e.error_code,e.metadata_json,e.extracted_at,
                      l.linked_at
               FROM attachment_asset_extractions l
               JOIN attachment_extractions e ON e.id=l.extraction_id
               WHERE l.asset_id=? AND l.source_artifact_id=? AND l.workspace_id=?
               ORDER BY l.linked_at DESC,l.extractor_version DESC
               LIMIT 1""",
            (asset_id, asset["source_artifact_id"], workspace_id),
        ).fetchone()
        extraction = None
        if extraction_row:
            extraction = dict(extraction_row)
            extraction["metadata"] = json.loads(extraction.pop("metadata_json"))

        indexed = connection.execute(
            "SELECT 1 FROM attachments_fts WHERE asset_id=? LIMIT 1",
            (asset_id,),
        ).fetchone() is not None

        return {
            "asset": asset,
            "library_records": library_records,
            "references": references,
            "extraction": extraction,
            "is_indexed": indexed,
        }

def create_semantic_archive_analysis_job(
    database: Database,
    *,
    workspace_id: str,
    source_artifact_id: str,
    prompt_version: str,
    segmentation_version: str,
    pipeline_version: str,
    include_strategies: bool,
    new_job: bool = False,
) -> tuple[str, bool]:
    """Create or resume a versioned semantic archive job.

    Returns (job_id, already_completed). The conversation manifest is a stable
    snapshot; a changed manifest requires an explicit new job.
    """
    now = utc_now()
    job_type = "semantic_archive_analysis"
    with database.transaction() as connection:
        source = connection.execute(
            """SELECT id,provider,source_type,sha256,parse_status,retention_state
               FROM source_artifacts
               WHERE id=? AND workspace_id=?""",
            (source_artifact_id, workspace_id),
        ).fetchone()
        if not source:
            raise LookupError("Source artifact was not found in this workspace")
        if source["retention_state"] != "retain":
            raise PermissionError("The selected source is not retained for semantic processing")
        if source["parse_status"] not in {"complete", "partial"}:
            raise ValueError("The source import must complete before semantic processing")

        policy = connection.execute(
            """SELECT allow_store,allow_derive,allow_strategy_analysis
               FROM provider_policies
               WHERE workspace_id=? AND provider=? AND product='consumer_chat'""",
            (workspace_id, source["provider"]),
        ).fetchone()
        if not policy or not policy["allow_store"]:
            raise PermissionError("Local storage permission is disabled for this source")
        if not policy["allow_derive"]:
            raise PermissionError("Semantic derivation is disabled for this source")
        if bool(policy["allow_strategy_analysis"]) != include_strategies:
            raise PermissionError("Strategy-analysis configuration changed; create a new job")

        rows = connection.execute(
            """SELECT c.id,COUNT(m.id) AS message_count,
                      SUM(CASE WHEN m.role='user' THEN 1 ELSE 0 END) AS user_message_count
               FROM conversations c
               LEFT JOIN messages m ON m.conversation_id=c.id
               WHERE c.workspace_id=? AND c.source_artifact_id=?
               GROUP BY c.id
               ORDER BY c.imported_at,c.id""",
            (workspace_id, source_artifact_id),
        ).fetchall()
        manifest: list[dict[str, Any]] = []
        total_episodes = 0
        for row in rows:
            message_count = int(row["message_count"] or 0)
            if message_count == 0:
                continue
            user_message_count = int(row["user_message_count"] or 0)
            episode_count = user_message_count if user_message_count else 1
            manifest.append({
                "conversation_id": str(row["id"]),
                "episode_count": episode_count,
            })
            total_episodes += episode_count
        if not manifest or total_episodes == 0:
            raise ValueError("The selected source contains no conversations with analyzable messages")

        manifest_hash = hashlib.sha256(
            json_compact(manifest).encode("utf-8")
        ).hexdigest()
        source_sha256 = str(source["sha256"] or "")
        expected = {
            "schema_version": "1.0",
            "source_artifact_id": source_artifact_id,
            "source_sha256": source_sha256,
            "provider": str(source["provider"]),
            "prompt_version": prompt_version,
            "segmentation_version": segmentation_version,
            "pipeline_version": pipeline_version,
            "include_strategies": bool(include_strategies),
            "conversation_manifest": manifest,
            "manifest_hash": manifest_hash,
            "total_episodes": total_episodes,
        }

        previous = connection.execute(
            """SELECT id,status,payload_json FROM processing_jobs
               WHERE workspace_id=? AND job_type=? AND entity_id=?
               ORDER BY created_at DESC LIMIT 1""",
            (workspace_id, job_type, source_artifact_id),
        ).fetchone()
        if previous and new_job:
            if previous["status"] in {"queued", "running"}:
                raise RuntimeError(
                    "An existing semantic archive job is active. Resume or cancel it before creating a new job."
                )
        elif previous:
            previous_payload = json.loads(previous["payload_json"])
            comparable = (
                "schema_version",
                "source_artifact_id",
                "source_sha256",
                "provider",
                "prompt_version",
                "segmentation_version",
                "pipeline_version",
                "include_strategies",
                "manifest_hash",
                "total_episodes",
            )
            if any(previous_payload.get(key) != expected.get(key) for key in comparable):
                raise ValueError(
                    "The source or semantic pipeline changed since the previous job. "
                    "Review the source and pass --new-job to create a new processing run."
                )
            if previous_payload.get("conversation_manifest") != manifest:
                raise ValueError(
                    "The source conversation manifest changed. Pass --new-job to create a new run."
                )
            return str(previous["id"]), previous["status"] == "completed"

        job_id = new_id()
        payload = {
            **expected,
            "next_conversation_index": 0,
            "next_episode_no": 1,
            "completed_episodes": 0,
            "new_runs": 0,
            "replayed_runs": 0,
        }
        connection.execute(
            """INSERT INTO processing_jobs(
                id,workspace_id,job_type,entity_id,status,progress,attempts,max_attempts,
                payload_json,created_at,updated_at
            ) VALUES (?,?,?,?,'queued',0,0,100,?,?,?)""",
            (
                job_id,
                workspace_id,
                job_type,
                source_artifact_id,
                json_compact(payload),
                now,
                now,
            ),
        )
        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?, 'user','semantic_archive.job_created',
                      'source_artifact',?,?,?)""",
            (
                new_id(),
                workspace_id,
                source_artifact_id,
                json_compact({
                    "job_id": job_id,
                    "conversation_count": len(manifest),
                    "total_episodes": total_episodes,
                    "manifest_hash": manifest_hash,
                    "prompt_version": prompt_version,
                    "segmentation_version": segmentation_version,
                }),
                now,
            ),
        )
    return job_id, False


def get_semantic_archive_analysis_job(
    database: Database,
    *,
    workspace_id: str,
    job_id: str,
) -> dict[str, Any] | None:
    with closing(database.connect()) as connection:
        row = connection.execute(
            """SELECT id,entity_id,status,progress,attempts,max_attempts,
                      error_code,error_message_safe,payload_json,updated_at
               FROM processing_jobs
               WHERE id=? AND workspace_id=? AND job_type='semantic_archive_analysis'""",
            (job_id, workspace_id),
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        return result


def begin_semantic_archive_analysis_job(
    database: Database,
    *,
    workspace_id: str,
    job_id: str,
    stale_after_seconds: int = 600,
) -> None:
    """Claim a queued/failed/cancelled job or reclaim an inactive worker lease."""
    now = utc_now()
    with database.transaction() as connection:
        row = connection.execute(
            """SELECT status,attempts,max_attempts,
                      (julianday(?) - julianday(updated_at)) * 86400.0 AS idle_seconds
               FROM processing_jobs
               WHERE id=? AND workspace_id=? AND job_type='semantic_archive_analysis'""",
            (now, job_id, workspace_id),
        ).fetchone()
        if not row:
            raise LookupError("Semantic archive job was not found")
        if row["status"] == "completed":
            return
        if row["status"] == "running":
            idle_seconds = float(row["idle_seconds"] or 0)
            if idle_seconds < stale_after_seconds:
                raise RuntimeError(
                    "This semantic archive job is already active in another process"
                )
        if int(row["attempts"]) >= int(row["max_attempts"]):
            raise RuntimeError("Semantic archive job reached its retry limit")
        connection.execute(
            """UPDATE processing_jobs
               SET status='running',attempts=attempts+1,
                   started_at=COALESCE(started_at,?),updated_at=?,
                   error_code=NULL,error_message_safe=NULL
               WHERE id=? AND workspace_id=? AND job_type='semantic_archive_analysis'""",
            (now, now, job_id, workspace_id),
        )


def checkpoint_semantic_archive_analysis_job(
    database: Database,
    *,
    workspace_id: str,
    job_id: str,
    expected_conversation_index: int,
    expected_episode_no: int,
    next_conversation_index: int,
    next_episode_no: int,
    replayed: bool,
) -> dict[str, Any]:
    """Advance one episode cursor after its semantic run has been persisted."""
    now = utc_now()
    with database.transaction() as connection:
        row = connection.execute(
            """SELECT entity_id,status,payload_json FROM processing_jobs
               WHERE id=? AND workspace_id=? AND job_type='semantic_archive_analysis'""",
            (job_id, workspace_id),
        ).fetchone()
        if not row:
            raise LookupError("Semantic archive job was not found")
        if row["status"] != "running":
            raise RuntimeError("Semantic archive job is no longer running")
        payload = json.loads(row["payload_json"])
        current_conversation_index = int(payload["next_conversation_index"])
        current_episode_no = int(payload["next_episode_no"])
        if (
            current_conversation_index != expected_conversation_index
            or current_episode_no != expected_episode_no
        ):
            raise RuntimeError("Semantic archive checkpoint moved unexpectedly")

        payload["next_conversation_index"] = next_conversation_index
        payload["next_episode_no"] = next_episode_no
        payload["completed_episodes"] = int(payload["completed_episodes"]) + 1
        count_key = "replayed_runs" if replayed else "new_runs"
        payload[count_key] = int(payload.get(count_key, 0)) + 1
        total_episodes = max(int(payload["total_episodes"]), 1)
        progress = min(int(payload["completed_episodes"]) / total_episodes, 1.0)
        completed = next_conversation_index >= len(payload["conversation_manifest"])
        if completed:
            progress = 1.0
        connection.execute(
            """UPDATE processing_jobs
               SET payload_json=?,progress=?,status=?,updated_at=?,completed_at=?
               WHERE id=? AND workspace_id=?""",
            (
                json_compact(payload),
                progress,
                "completed" if completed else "running",
                now,
                now if completed else None,
                job_id,
                workspace_id,
            ),
        )
        connection.execute(
            """INSERT INTO audit_events(
                id,workspace_id,actor,action,entity_type,entity_id,details_json,created_at
            ) VALUES (?,?, 'user','semantic_archive.episode_checkpointed',
                      'processing_job',?,?,?)""",
            (
                new_id(),
                workspace_id,
                job_id,
                json_compact({
                    "conversation_index": expected_conversation_index,
                    "episode_no": expected_episode_no,
                    "completed_episodes": payload["completed_episodes"],
                    "progress": progress,
                    "replayed": replayed,
                }),
                now,
            ),
        )
        return {
            "status": "completed" if completed else "running",
            "progress": progress,
            "payload": payload,
        }


def pause_semantic_archive_analysis_job(
    database: Database,
    *,
    workspace_id: str,
    job_id: str,
) -> None:
    now = utc_now()
    with database.transaction() as connection:
        cursor = connection.execute(
            """UPDATE processing_jobs SET status='queued',updated_at=?
               WHERE id=? AND workspace_id=? AND job_type='semantic_archive_analysis'
                 AND status='running'""",
            (now, job_id, workspace_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Semantic archive job could not be paused at an episode boundary")


def cancel_semantic_archive_analysis_job(
    database: Database,
    *,
    workspace_id: str,
    job_id: str,
) -> None:
    now = utc_now()
    with database.transaction() as connection:
        cursor = connection.execute(
            """UPDATE processing_jobs SET status='cancelled',updated_at=?
               WHERE id=? AND workspace_id=? AND job_type='semantic_archive_analysis'
                 AND status IN ('running','queued')""",
            (now, job_id, workspace_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Semantic archive job could not be cancelled")


def fail_semantic_archive_analysis_job(
    database: Database,
    *,
    workspace_id: str,
    job_id: str,
    error_code: str,
    safe_message: str,
) -> None:
    now = utc_now()
    with database.transaction() as connection:
        cursor = connection.execute(
            """UPDATE processing_jobs
               SET status='failed',error_code=?,error_message_safe=?,updated_at=?
               WHERE id=? AND workspace_id=? AND job_type='semantic_archive_analysis'
                 AND status='running'""",
            (error_code[:80], safe_message[:500], now, job_id, workspace_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Semantic archive job could not be marked as failed")
