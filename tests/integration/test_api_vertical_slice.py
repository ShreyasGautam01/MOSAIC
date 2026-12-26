from __future__ import annotations


def _review_provider(client, provider: str, *, status: str = "allowed_with_conditions"):
    return client.put(
        f"/api/v1/settings/providers/{provider}/policy-review",
        json={
            "policy_url": f"https://policy.example.test/{provider}",
            "policy_version": "fixture-review-2026-11-03",
            "policy_status": status,
            "notes": "User-reviewed test fixture. This is not a legal determination.",
            "user_acknowledged": True,
        },
    )


def _import_zip(client, payload: bytes):
    return client.post(
        "/api/v1/imports",
        files={"file": ("conversations.zip", payload, "application/zip")},
        data={
            "confirm_local_storage": "true",
            "enable_local_indexing": "true",
            "enable_semantic_analysis": "true",
            "enable_strategy_analysis": "true",
            "enable_cross_provider_transfer": "false",
        },
    )


def _manual_handoff(client, conversation_id: str) -> str:
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis-packet",
        json={"destination_provider": "manual", "include_strategies": False},
    )
    assert response.status_code == 200, response.text
    return response.json()["handoff_id"]


def test_import_search_report_and_duplicate(client, chatgpt_zip) -> None:
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    imported = _import_zip(client, chatgpt_zip)
    assert imported.status_code == 200, imported.text
    result = imported.json()
    assert result["provider"] == "chatgpt"
    assert result["conversation_count"] == 1
    assert result["message_count"] == 3

    conversations = client.get("/api/v1/conversations").json()
    assert len(conversations) == 1
    conversation_id = conversations[0]["id"]

    detail = client.get(f"/api/v1/conversations/{conversation_id}")
    assert detail.status_code == 200
    assert detail.json()["messages"][0]["content_text"] == "How should I index a SQLite table?"

    report = client.get(f"/api/v1/conversations/{conversation_id}/report").json()
    assert report["message_count"] == 3
    assert len(report["episodes"]) == 2

    search = client.get("/api/v1/search", params={"q": "query plan"})
    assert search.status_code == 200
    assert search.json()[0]["conversation_id"] == conversation_id

    duplicate = _import_zip(client, chatgpt_zip)
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["conversation_count"] == 0


def test_attachment_detail_endpoint_returns_not_found_for_unknown_asset(client) -> None:
    response = client.get("/api/v1/attachments/not-a-real-asset")
    assert response.status_code == 404
    assert response.json()["detail"] == "Attachment not found"


def test_attachment_search_endpoint_is_workspace_scoped_and_validates_limits(client) -> None:
    empty = client.get("/api/v1/search/attachments", params={"q": "quantum"})
    assert empty.status_code == 200
    assert empty.json() == []

    invalid_limit = client.get(
        "/api/v1/search/attachments", params={"q": "quantum", "limit": 0}
    )
    assert invalid_limit.status_code == 400

    long_query = client.get(
        "/api/v1/search/attachments", params={"q": "x" * 301}
    )
    assert long_query.status_code == 400


def test_import_requires_explicit_local_storage_confirmation(client, chatgpt_zip) -> None:
    response = client.post(
        "/api/v1/imports",
        files={"file": ("conversations.zip", chatgpt_zip, "application/zip")},
        data={"confirm_local_storage": "false", "enable_local_indexing": "true"},
    )
    assert response.status_code == 400
    assert "Confirm" in response.json()["detail"]


def test_source_linked_analysis_candidates_and_transfer_gate(client, chatgpt_zip) -> None:
    _import_zip(client, chatgpt_zip)
    conversation = client.get("/api/v1/conversations").json()[0]
    conversation_id = conversation["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    user_message = messages[0]
    assistant_message = messages[1]

    assert _review_provider(client, "chatgpt").status_code == 200
    packet = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis-packet",
        json={"destination_provider": "chatgpt", "include_strategies": True},
    )
    assert packet.status_code == 200
    assert user_message["id"] in packet.json()["prompt"]
    assert "hidden chain-of-thought" in packet.json()["prompt"]

    submitted = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={
            "handoff_id": packet.json()["handoff_id"],
            "confirm_local_storage": True,
            "analysis": {
                "summary": "The discussion recommends diagnosis before indexing.",
                "items": [{
                    "kind": "procedure",
                    "scope": "general",
                    "canonical_text": "Inspect the query plan before adding an index.",
                    "description": "Use observed query cost to identify the bottleneck.",
                    "interpretation_class": "explicit",
                    "source_message_ids": [assistant_message["id"]],
                    "exact_span": "Inspect the query plan before adding an index.",
                    "strategy_labels": ["diagnostic_first"],
                }],
            },
        },
    )
    assert submitted.status_code == 200, submitted.text
    item_id = submitted.json()["created"][0]["id"]
    assert client.get("/api/v1/knowledge").json()[0]["status"] == "candidate"
    sources = client.get(f"/api/v1/knowledge/{item_id}/sources")
    assert sources.status_code == 200
    assert sources.json()[0]["message_id"] == assistant_message["id"]

    objective = client.post("/api/v1/objectives", json={
        "title": "Improve query diagnostics",
        "objective_text": "Review a database indexing approach.",
        "constraints": ["Keep the design lightweight"],
    })
    objective_id = objective.json()["objective_id"]
    denied = client.post(
        f"/api/v1/objectives/{objective_id}/packets",
        json={"destination_provider": "claude", "requested_role": "Critically review",
              "knowledge_item_ids": [item_id]},
    )
    assert denied.status_code == 403

    permissions = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={"allow_store": True, "allow_index": True, "allow_derive": True,
              "allow_strategy_analysis": True, "allow_cross_provider_transfer": True},
    )
    assert permissions.status_code == 200
    assert _review_provider(client, "chatgpt").status_code == 200
    assert _review_provider(client, "claude").status_code == 200
    review = client.post(
        f"/api/v1/knowledge/{item_id}/review",
        json={"decision": "confirm", "rationale": "Confirmed for this user-owned workspace."},
    )
    assert review.status_code == 200
    allowed = client.post(
        f"/api/v1/objectives/{objective_id}/packets",
        json={"destination_provider": "claude", "requested_role": "Critically review",
              "knowledge_item_ids": [item_id]},
    )
    assert allowed.status_code == 200, allowed.text
    assert "Inspect the query plan" in allowed.json()["body_text"]

    spoofed_response = client.post(
        f"/api/v1/objectives/{objective_id}/responses",
        json={"session_id": allowed.json()["session_id"], "provider": "groq",
              "model_label": "test-model", "response_text": "Review response.",
              "confirm_local_storage": True},
    )
    assert spoofed_response.status_code == 422

    saved_response = client.post(
        f"/api/v1/objectives/{objective_id}/responses",
        json={"session_id": allowed.json()["session_id"],
              "model_label": "test-model", "response_text": "Review response.",
              "confirm_local_storage": True},
    )
    assert saved_response.status_code == 200
    with client.app.state.database.connect() as connection:
        stored = connection.execute(
            "SELECT provider,metadata_json FROM model_responses WHERE id=?",
            (saved_response.json()["response_id"],),
        ).fetchone()
    assert stored["provider"] == "claude"
    assert "user_attested_context_packet_destination" in stored["metadata_json"]
    replayed = client.post(
        f"/api/v1/objectives/{objective_id}/responses",
        json={"session_id": allowed.json()["session_id"],
              "model_label": "test-model", "response_text": "Second response.",
              "confirm_local_storage": True},
    )
    assert replayed.status_code == 400
    assert "already received" in replayed.json()["detail"].lower()


def test_disabling_provider_indexing_removes_message_and_knowledge_search(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    handoff_id = _manual_handoff(client, conversation_id)
    analysis = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={
            "handoff_id": handoff_id,
            "confirm_manual_authorship": True,
            "analysis": {
                "summary": "Query-plan reasoning",
                "items": [{
                    "kind": "concept", "scope": "general",
                    "canonical_text": "Query plans reveal database access strategy",
                    "description": "Inspect the query plan before adding an index.",
                    "interpretation_class": "explicit",
                    "source_message_ids": [messages[1]["id"]],
                }],
            },
        },
    )
    assert analysis.status_code == 200, analysis.text
    assert client.get("/api/v1/search", params={"q": "query plan"}).json()
    assert client.get("/api/v1/search/knowledge", params={"q": "query plan"}).json()

    disabled = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={"allow_store": True, "allow_index": False, "allow_derive": True,
              "allow_strategy_analysis": True, "allow_cross_provider_transfer": False},
    )
    assert disabled.status_code == 200
    assert client.get("/api/v1/search", params={"q": "query plan"}).json() == []
    assert client.get("/api/v1/search/knowledge", params={"q": "query plan"}).json() == []

    enabled = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={"allow_store": True, "allow_index": True, "allow_derive": True,
              "allow_strategy_analysis": True, "allow_cross_provider_transfer": False},
    )
    assert enabled.status_code == 200
    assert client.get("/api/v1/search", params={"q": "query plan"}).json()
    assert client.get("/api/v1/search/knowledge", params={"q": "query plan"}).json()


def test_untrusted_browser_origin_is_rejected(client):
    response = client.get("/api/v1/health", headers={"Origin": "https://attacker.invalid"})
    assert response.status_code == 403


def test_knowledge_review_is_explicit_versioned_and_audited(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    handoff_id = _manual_handoff(client, conversation_id)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": handoff_id, "confirm_manual_authorship": True, "analysis": {"summary": "", "items": [{
            "kind": "claim", "scope": "personal", "canonical_text": "Query plans expose execution choices.",
            "description": "", "interpretation_class": "explicit",
            "source_message_ids": [messages[1]["id"]],
        }]}},
    )
    assert response.status_code == 200
    item_id = response.json()["created"][0]["id"]
    reviewed = client.post(f"/api/v1/knowledge/{item_id}/review", json={
        "decision": "confirm", "rationale": "The cited source supports this interpretation.",
    })
    assert reviewed.status_code == 200
    assert reviewed.json()["status"] == "user_confirmed"
    assert reviewed.json()["version"] == 2
    item = next(item for item in client.get("/api/v1/knowledge").json() if item["id"] == item_id)
    assert item["interpretation_class"] == "user_confirmed"
    assert item["version"] == 2


def test_exact_quotes_must_match_the_cited_message(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    handoff_id = _manual_handoff(client, conversation_id)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": handoff_id, "confirm_manual_authorship": True, "analysis": {"summary": "", "items": [{
            "kind": "claim", "scope": "personal", "canonical_text": "A supported claim.",
            "description": "", "interpretation_class": "explicit",
            "source_message_ids": [messages[1]["id"]], "exact_span": "This exact quote does not exist.",
        }]}},
    )
    assert response.status_code == 422
    assert "verbatim" in response.json()["detail"]


def test_external_analysis_cannot_mark_knowledge_as_user_confirmed(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    handoff_id = _manual_handoff(client, conversation_id)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": handoff_id, "confirm_manual_authorship": True, "analysis": {"summary": "", "items": [{
            "kind": "claim", "scope": "personal", "canonical_text": "A claim.",
            "description": "", "interpretation_class": "user_confirmed",
            "source_message_ids": [messages[1]["id"]],
        }]}},
    )
    assert response.status_code == 422
    assert "only the user" in response.json()["detail"].lower()


def test_context_packet_rejects_candidate_until_user_confirms(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    handoff_id = _manual_handoff(client, conversation_id)
    created = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": handoff_id, "confirm_manual_authorship": True, "analysis": {"summary": "", "items": [{
            "kind": "procedure",
            "scope": "general",
            "canonical_text": "Inspect query plans before adding indexes.",
            "description": "A source-grounded procedure awaiting review.",
            "interpretation_class": "explicit",
            "source_message_ids": [messages[1]["id"]],
        }]}},
    )
    assert created.status_code == 200, created.text
    knowledge_id = created.json()["created"][0]["id"]

    permissions = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={"allow_store": True, "allow_index": True, "allow_derive": True,
              "allow_strategy_analysis": True, "allow_cross_provider_transfer": True},
    )
    assert permissions.status_code == 200
    assert _review_provider(client, "chatgpt").status_code == 200
    assert _review_provider(client, "claude").status_code == 200
    objective = client.post("/api/v1/objectives", json={
        "title": "Review a database procedure",
        "objective_text": "Evaluate the supplied method.",
    }).json()["objective_id"]
    packet_request = {
        "destination_provider": "claude",
        "requested_role": "Critically review the selected knowledge.",
        "knowledge_item_ids": [knowledge_id],
    }

    rejected = client.post(f"/api/v1/objectives/{objective}/packets", json=packet_request)
    assert rejected.status_code == 403
    assert "user-confirmed or validated" in rejected.json()["detail"]

    reviewed = client.post(f"/api/v1/knowledge/{knowledge_id}/review", json={
        "decision": "confirm", "rationale": "The cited conversation supports this procedure.",
    })
    assert reviewed.status_code == 200
    accepted = client.post(f"/api/v1/objectives/{objective}/packets", json=packet_request)
    assert accepted.status_code == 200, accepted.text
    assert "Inspect query plans before adding indexes" in accepted.json()["body_text"]


def test_mixed_provider_knowledge_is_not_indexed_until_all_sources_allow_it(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    handoff_id = _manual_handoff(client, conversation_id)
    analysis = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": handoff_id, "confirm_manual_authorship": True, "analysis": {"summary": "", "items": [{
            "kind": "concept", "scope": "general",
            "canonical_text": "Cross-provider indexing permission invariant",
            "description": "Indexing must respect every provider source linked to a knowledge item.",
            "interpretation_class": "explicit", "source_message_ids": [messages[1]["id"]],
        }]}},
    )
    assert analysis.status_code == 200, analysis.text
    knowledge_id = analysis.json()["created"][0]["id"]
    assert client.get("/api/v1/search/knowledge", params={"q": "cross-provider indexing"}).json()

    # Introduce a second provider-backed evidence source whose local indexing is disabled.
    assert client.put("/api/v1/settings/providers/manual/permissions", json={
        "allow_store": True, "allow_index": False, "allow_derive": True,
        "allow_strategy_analysis": False, "allow_cross_provider_transfer": False,
    }).status_code == 200
    database = client.app.state.database
    workspace_id = client.app.state.workspace_id
    from mosaic.repositories import new_id, utc_now

    second_conversation_id = new_id()
    now = utc_now()
    with database.transaction() as connection:
        connection.execute(
            """INSERT INTO conversations(
                id,workspace_id,source_artifact_id,provider,provider_conversation_id,title,
                started_at,ended_at,imported_at,content_hash,metadata_json
            ) VALUES (?,?,NULL,'manual',NULL,'Unindexed source',NULL,NULL,?,NULL,'{}')""",
            (second_conversation_id, workspace_id, now),
        )
        connection.execute(
            """INSERT INTO knowledge_evidence(
                id,knowledge_item_id,evidence_type,stance,source_artifact_id,conversation_id,
                message_id,experiment_run_id,external_reference,exact_span,note,created_at
            ) VALUES (?,?, 'external_reference','qualifies',NULL,?,NULL,NULL,?,NULL,?,?)""",
            (new_id(), knowledge_id, second_conversation_id, "manual://source-2",
             "Second source with stricter index policy.", now),
        )
    assert client.get("/api/v1/search/knowledge", params={"q": "cross-provider indexing"}).json() == []

    enabled = client.put("/api/v1/settings/providers/manual/permissions", json={
        "allow_store": True, "allow_index": True, "allow_derive": True,
        "allow_strategy_analysis": False, "allow_cross_provider_transfer": False,
    })
    assert enabled.status_code == 200
    assert client.get("/api/v1/search/knowledge", params={"q": "cross-provider indexing"}).json()


def test_provider_policy_review_requires_explicit_acknowledgement_and_https(client):
    missing_ack = client.put("/api/v1/settings/providers/chatgpt/policy-review", json={
        "policy_url": "https://policy.example.test/chatgpt",
        "policy_version": "terms-2026-11",
        "policy_status": "allowed_with_conditions",
        "notes": "Conditions reviewed.",
    })
    assert missing_ack.status_code == 422

    insecure_url = client.put("/api/v1/settings/providers/chatgpt/policy-review", json={
        "policy_url": "http://policy.example.test/chatgpt",
        "policy_version": "terms-2026-11",
        "policy_status": "allowed_with_conditions",
        "notes": "Conditions reviewed.",
        "user_acknowledged": True,
    })
    assert insecure_url.status_code == 422

    reviewed = _review_provider(client, "chatgpt")
    assert reviewed.status_code == 200
    assert reviewed.json()["policy_status"] == "allowed_with_conditions"
    assert reviewed.json()["reviewed_by"] == "local_user"


def test_restricted_provider_policy_blocks_cross_provider_handoff(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    assert client.put("/api/v1/settings/providers/chatgpt/permissions", json={
        "allow_store": True, "allow_index": True, "allow_derive": True,
        "allow_strategy_analysis": False, "allow_cross_provider_transfer": True,
    }).status_code == 200
    assert _review_provider(client, "chatgpt").status_code == 200
    assert _review_provider(client, "claude", status="restricted").status_code == 200
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis-packet",
        json={"destination_provider": "claude", "include_strategies": False},
    )
    assert response.status_code == 403
    assert "not marked allowed_with_conditions" in response.json()["detail"]


def test_import_can_store_without_enabling_local_indexing(client, chatgpt_zip):
    response = client.post(
        "/api/v1/imports",
        files={"file": ("conversations.zip", chatgpt_zip, "application/zip")},
        data={"confirm_local_storage": "true", "enable_local_indexing": "false"},
    )
    assert response.status_code == 200, response.text
    conversation = client.get("/api/v1/conversations").json()[0]
    assert conversation["message_count"] == 3
    assert client.get("/api/v1/search", params={"q": "query plan"}).json() == []
    policy = client.get("/api/v1/settings/providers").json()[0]
    assert policy["allow_store"] == 1
    assert policy["allow_index"] == 0


def test_external_analysis_requires_server_handoff_and_cannot_spoof_provider(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    assert _review_provider(client, "chatgpt").status_code == 200
    packet = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis-packet",
        json={"destination_provider": "chatgpt"},
    )
    assert packet.status_code == 200, packet.text
    payload = {"summary": "A returned observation.", "items": [{
        "kind": "claim", "scope": "personal", "canonical_text": "The query plan reveals a scan.",
        "description": "Source-linked candidate.", "interpretation_class": "explicit",
        "source_message_ids": [messages[1]["id"]],
    }]}

    spoofed = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"analysis_provider": "local", "analysis": payload},
    )
    assert spoofed.status_code == 422  # Unknown field and missing server-issued handoff.

    missing_consent = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": packet.json()["handoff_id"], "analysis": payload},
    )
    assert missing_consent.status_code == 400
    assert "confirm local storage" in missing_consent.json()["detail"].lower()

    accepted = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": packet.json()["handoff_id"],
              "confirm_local_storage": True, "analysis": payload},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["analysis_provider"] == "chatgpt"
    assert client.get("/api/v1/settings/providers").json()[0]["allow_store"] == 1

    replay = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": packet.json()["handoff_id"],
              "confirm_local_storage": True, "analysis": payload},
    )
    assert replay.status_code == 409
    assert "already been used" in replay.json()["detail"].lower()


def test_handoff_rechecks_cross_provider_permissions_at_ingestion(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    assert client.put("/api/v1/settings/providers/chatgpt/permissions", json={
        "allow_store": True, "allow_index": True, "allow_derive": True,
        "allow_strategy_analysis": True, "allow_cross_provider_transfer": True,
    }).status_code == 200
    assert _review_provider(client, "chatgpt").status_code == 200
    assert _review_provider(client, "claude").status_code == 200
    packet = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis-packet",
        json={"destination_provider": "claude"},
    )
    assert packet.status_code == 200, packet.text

    # Revoke source transfer permission after packet creation. Ingestion must re-check.
    assert client.put("/api/v1/settings/providers/chatgpt/permissions", json={
        "allow_store": True, "allow_index": True, "allow_derive": True,
        "allow_strategy_analysis": True, "allow_cross_provider_transfer": False,
    }).status_code == 200
    rejected = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": packet.json()["handoff_id"],
              "confirm_local_storage": True, "analysis": {"summary": "", "items": [{
                  "kind": "claim", "scope": "personal", "canonical_text": "A source-grounded claim.",
                  "description": "", "interpretation_class": "explicit",
                  "source_message_ids": [messages[1]["id"]],
              }]}},
    )
    assert rejected.status_code == 403
    assert "cross-provider" in rejected.json()["detail"].lower()
    assert client.get("/api/v1/knowledge").json() == []


def test_analysis_handoff_is_bound_to_conversation_and_expires(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    handoff_id = _manual_handoff(client, conversation_id)
    database = client.app.state.database
    with database.transaction() as connection:
        connection.execute(
            "UPDATE analysis_handoffs SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
            (handoff_id,),
        )
    expired = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": handoff_id, "confirm_manual_authorship": True, "analysis": {"summary": "", "items": []}},
    )
    assert expired.status_code == 409
    assert "expired" in expired.json()["detail"].lower()


def test_manual_analysis_requires_explicit_authorship_attestation(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    handoff_id = _manual_handoff(client, conversation_id)
    payload = {"summary": "", "items": []}
    rejected = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": handoff_id, "analysis": payload},
    )
    assert rejected.status_code == 400
    assert "manually authored analysis" in rejected.json()["detail"].lower()


def test_external_policy_is_rechecked_after_handoff_creation(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    assert client.put("/api/v1/settings/providers/chatgpt/permissions", json={
        "allow_store": True, "allow_index": True, "allow_derive": True,
        "allow_strategy_analysis": True, "allow_cross_provider_transfer": True,
    }).status_code == 200
    assert _review_provider(client, "chatgpt").status_code == 200
    assert _review_provider(client, "claude").status_code == 200
    packet = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis-packet",
        json={"destination_provider": "claude"},
    )
    assert packet.status_code == 200, packet.text
    assert _review_provider(client, "claude", status="restricted").status_code == 200

    rejected = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": packet.json()["handoff_id"],
              "confirm_local_storage": True, "analysis": {"summary": "", "items": [{
                  "kind": "claim", "scope": "personal", "canonical_text": "An attributed claim.",
                  "description": "", "interpretation_class": "explicit",
                  "source_message_ids": [messages[1]["id"]],
              }]}},
    )
    assert rejected.status_code == 403
    assert "claude" in rejected.json()["detail"].lower()
    assert client.get("/api/v1/knowledge").json() == []


def test_objective_response_rechecks_source_transfer_policy(client, chatgpt_zip):
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    messages = client.get(f"/api/v1/conversations/{conversation_id}").json()["messages"]
    candidate = client.post(
        f"/api/v1/conversations/{conversation_id}/analysis",
        json={"handoff_id": _manual_handoff(client, conversation_id),
              "confirm_manual_authorship": True, "analysis": {"summary": "", "items": [{
                  "kind": "procedure", "scope": "general",
                  "canonical_text": "Check query plan before indexing.", "description": "",
                  "interpretation_class": "explicit", "source_message_ids": [messages[1]["id"]],
              }]}},
    )
    assert candidate.status_code == 200, candidate.text
    knowledge_id = candidate.json()["created"][0]["id"]
    assert client.put("/api/v1/settings/providers/chatgpt/permissions", json={
        "allow_store": True, "allow_index": True, "allow_derive": True,
        "allow_strategy_analysis": True, "allow_cross_provider_transfer": True,
    }).status_code == 200
    assert _review_provider(client, "chatgpt").status_code == 200
    assert _review_provider(client, "claude").status_code == 200
    reviewed = client.post(f"/api/v1/knowledge/{knowledge_id}/review", json={
        "decision": "confirm", "rationale": "The method is supported by the source conversation.",
    })
    assert reviewed.status_code == 200
    objective_id = client.post("/api/v1/objectives", json={
        "title": "Review diagnostic procedure", "objective_text": "Check the method.",
    }).json()["objective_id"]
    packet = client.post(f"/api/v1/objectives/{objective_id}/packets", json={
        "destination_provider": "claude", "requested_role": "Critique the procedure.",
        "knowledge_item_ids": [knowledge_id],
    })
    assert packet.status_code == 200, packet.text

    # The source permission can be revoked after packet creation; returned response must be blocked.
    assert client.put("/api/v1/settings/providers/chatgpt/permissions", json={
        "allow_store": True, "allow_index": True, "allow_derive": True,
        "allow_strategy_analysis": True, "allow_cross_provider_transfer": False,
    }).status_code == 200
    blocked = client.post(f"/api/v1/objectives/{objective_id}/responses", json={
        "session_id": packet.json()["session_id"], "model_label": "test-model",
        "response_text": "A review response.", "confirm_local_storage": True,
    })
    assert blocked.status_code == 400
    assert "cross-provider transfer" in blocked.json()["detail"].lower()
def test_attachment_index_permission_is_independent_in_settings_api(client):
    updated = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={
            "allow_store": True,
            "allow_index": False,
            "allow_attachment_index": True,
            "allow_derive": False,
            "allow_strategy_analysis": False,
            "allow_cross_provider_transfer": False,
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["allow_attachment_index"] is True

    rows = client.get("/api/v1/settings/providers").json()
    chatgpt = next(row for row in rows if row["provider"] == "chatgpt")
    assert chatgpt["allow_index"] == 0
    assert chatgpt["allow_attachment_index"] == 1

    # Older API clients that omit the new permission must not reset it.
    legacy_update = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={
            "allow_store": True,
            "allow_index": True,
            "allow_derive": False,
            "allow_strategy_analysis": False,
            "allow_cross_provider_transfer": False,
        },
    )
    assert legacy_update.status_code == 200, legacy_update.text
    assert legacy_update.json()["allow_attachment_index"] is True
    preserved = next(
        row for row in client.get("/api/v1/settings/providers").json()
        if row["provider"] == "chatgpt"
    )
    assert preserved["allow_attachment_index"] == 1


def test_episode_analysis_preview_is_source_validated_and_not_persisted(
    client, chatgpt_zip, monkeypatch
) -> None:
    from mosaic.semantic.contracts import (
        EpisodeAnalysisSubmission,
        InteractionObservation,
        SemanticAssertion,
        EvidenceReference,
    )

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    report = client.get(f"/api/v1/conversations/{conversation_id}/report").json()
    episode = report["episodes"][0]
    messages = {message["id"]: message for message in conversation["messages"]}
    user_message_id = next(
        message_id for message_id in episode["message_ids"]
        if messages[message_id]["role"] == "user"
    )
    assistant_message_id = next(
        message_id for message_id in episode["message_ids"]
        if messages[message_id]["role"] == "assistant"
    )

    async def fake_analyse(settings, prompt):
        assert user_message_id in prompt
        assert assistant_message_id in prompt
        return EpisodeAnalysisSubmission(
            episode_summary="The episode discusses SQLite indexing.",
            intent_summary="The user asks for practical guidance.",
            interaction_observations=[InteractionObservation(
                event_type="question",
                actor_role="user",
                summary="The user asks how to index a SQLite table.",
                question_category="procedural",
                interpretation_class="explicit",
                source_message_ids=[user_message_id],
            )],
            assertions=[SemanticAssertion(
                assertion_text="The assistant recommends inspecting the query plan.",
                speaker_role="assistant",
                speech_act="proposed",
                evidence=[EvidenceReference(
                    source_type="message",
                    message_id=assistant_message_id,
                    stance="supports",
                )],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis-preview"
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["preview_only"] is True
    assert result["analysis"]["episode_summary"]
    assert result["analysis"]["interaction_observations"][0]["actor_role"] == "user"
    assert "not persisted" in result["notice"]
    assert client.get("/api/v1/knowledge").json() == []


def test_episode_analysis_preview_rejects_speaker_role_spoofing(
    client, chatgpt_zip, monkeypatch
) -> None:
    from mosaic.semantic.contracts import EpisodeAnalysisSubmission, InteractionObservation

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    report = client.get(f"/api/v1/conversations/{conversation_id}/report").json()
    episode = report["episodes"][0]
    user_message_id = next(
        message["id"] for message in conversation["messages"]
        if message["id"] in episode["message_ids"] and message["role"] == "user"
    )

    async def fake_analyse(settings, prompt):
        return EpisodeAnalysisSubmission(
            episode_summary="A fabricated attribution.",
            interaction_observations=[InteractionObservation(
                event_type="question",
                actor_role="assistant",
                summary="The assistant asked a question.",
                question_category="conceptual",
                source_message_ids=[user_message_id],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis-preview"
    )
    assert response.status_code == 422
    assert "actor role" in response.json()["detail"].lower()


def test_episode_analysis_preview_requires_derivation_permission(
    client, chatgpt_zip, monkeypatch
) -> None:
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    updated = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={
            "allow_store": True,
            "allow_index": True,
            "allow_attachment_index": False,
            "allow_derive": False,
            "allow_strategy_analysis": False,
            "allow_cross_provider_transfer": False,
        },
    )
    assert updated.status_code == 200

    def unexpected_call(*args, **kwargs):
        raise AssertionError("The local model must not be called without derivation permission")

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", unexpected_call)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis-preview"
    )
    assert response.status_code == 403
    assert "semantic analysis is disabled" in response.json()["detail"].lower()


def test_episode_analysis_is_persisted_as_candidates_and_idempotent(
    client, chatgpt_zip, monkeypatch
) -> None:
    from mosaic.semantic.contracts import (
        EpisodeAnalysisSubmission,
        InteractionObservation,
        KnowledgeCandidate,
        SemanticAssertion,
        EvidenceReference,
    )

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episode = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"][0]
    messages = {message["id"]: message for message in conversation["messages"]}
    user_message_id = next(
        message_id for message_id in episode["message_ids"]
        if messages[message_id]["role"] == "user"
    )
    assistant_message_id = next(
        message_id for message_id in episode["message_ids"]
        if messages[message_id]["role"] == "assistant"
    )
    calls = {"count": 0}

    async def fake_analyse(settings, prompt):
        calls["count"] += 1
        assert user_message_id in prompt
        assert assistant_message_id in prompt
        return EpisodeAnalysisSubmission(
            episode_summary="The episode discusses a technical concept.",
            intent_summary="The user wants practical understanding.",
            interaction_observations=[InteractionObservation(
                event_type="question",
                actor_role="user",
                summary="The user asks a procedural question.",
                question_category="procedural",
                interpretation_class="explicit",
                source_message_ids=[user_message_id],
            )],
            assertions=[SemanticAssertion(
                assertion_text="The assistant proposes a method.",
                speaker_role="assistant",
                speech_act="proposed",
                evidence=[EvidenceReference(
                    source_type="message",
                    message_id=assistant_message_id,
                    stance="supports",
                )],
            )],
            knowledge_items=[KnowledgeCandidate(
                kind="concept",
                scope="personal",
                canonical_text="Inspect the supplied evidence before choosing a method.",
                description="A candidate knowledge item from this episode.",
                interpretation_class="inferred",
                source_message_ids=[assistant_message_id],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    url = f"/api/v1/conversations/{conversation_id}/episodes/1/analysis"
    headers = {"Idempotency-Key": "si03-test-run-0001"}

    first = client.post(url, headers=headers)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result["persisted"] is True
    assert result["idempotent_replay"] is False
    assert result["candidate_knowledge_count"] == 1
    assert result["semantic_observation_count"] == 2
    assert result["semantic_evidence_count"] == 2
    assert result["candidate_knowledge"][0]["status"] == "candidate"
    assert calls["count"] == 1

    second = client.post(url, headers=headers)
    assert second.status_code == 200, second.text
    replay = second.json()
    assert replay["idempotent_replay"] is True
    assert replay["semantic_run_id"] == result["semantic_run_id"]
    assert replay["candidate_knowledge_count"] == 1
    assert calls["count"] == 1
    assert len(client.get("/api/v1/knowledge").json()) == 1


def test_episode_analysis_rejects_fabricated_source_reference_without_persisting(
    client, chatgpt_zip, monkeypatch
) -> None:
    from mosaic.semantic.contracts import EpisodeAnalysisSubmission, InteractionObservation

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]

    async def fake_analyse(settings, prompt):
        return EpisodeAnalysisSubmission(
            episode_summary="Invalid source reference.",
            interaction_observations=[InteractionObservation(
                event_type="question",
                actor_role="user",
                summary="A fabricated question reference.",
                question_category="factual",
                source_message_ids=["not-a-message-in-this-episode"],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers={"Idempotency-Key": "si03-invalid-ref-0001"},
    )
    assert response.status_code == 422
    assert "outside the episode" in response.json()["detail"]
    assert client.get("/api/v1/knowledge").json() == []


def test_episode_analysis_requires_strategy_permission(
    client, chatgpt_zip, monkeypatch
) -> None:
    from mosaic.semantic.contracts import (
        EpisodeAnalysisSubmission,
        ReasoningObservation,
        EvidenceReference,
    )

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    permissions = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={
            "allow_store": True,
            "allow_index": True,
            "allow_attachment_index": False,
            "allow_derive": True,
            "allow_strategy_analysis": False,
            "allow_cross_provider_transfer": False,
        },
    )
    assert permissions.status_code == 200, permissions.text
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episode = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"][0]
    assistant_message_id = next(
        message["id"] for message in conversation["messages"]
        if message["id"] in episode["message_ids"] and message["role"] == "assistant"
    )

    async def fake_analyse(settings, prompt):
        return EpisodeAnalysisSubmission(
            episode_summary="Strategy permission test.",
            reasoning_observations=[ReasoningObservation(
                behaviour="verification",
                actor_role="assistant",
                observation="The assistant recommends verification.",
                evidence=[EvidenceReference(
                    source_type="message",
                    message_id=assistant_message_id,
                    stance="context_only",
                )],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers={"Idempotency-Key": "si03-strategy-check-0001"},
    )
    assert response.status_code == 403
    assert "strategy analysis is disabled" in response.json()["detail"].lower()
    assert client.get("/api/v1/knowledge").json() == []


def test_episode_analysis_idempotency_key_cannot_be_reused_for_different_episode(
    client, chatgpt_zip, monkeypatch
) -> None:
    from mosaic.semantic.contracts import EpisodeAnalysisSubmission

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]

    async def fake_analyse(settings, prompt):
        return EpisodeAnalysisSubmission(episode_summary="A minimal analysis.")

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    headers = {"Idempotency-Key": "si03-reused-key-0001"}
    first = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers=headers,
    )
    assert first.status_code == 200, first.text

    episodes = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"]
    if len(episodes) < 2:
        return
    second = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/2/analysis",
        headers=headers,
    )
    assert second.status_code == 409


def test_episode_analysis_requires_local_storage_permission(
    client, chatgpt_zip, monkeypatch
) -> None:
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    updated = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={
            "allow_store": False,
            "allow_index": True,
            "allow_attachment_index": False,
            "allow_derive": True,
            "allow_strategy_analysis": True,
            "allow_cross_provider_transfer": False,
        },
    )
    assert updated.status_code == 200

    def unexpected_call(*args, **kwargs):
        raise AssertionError("The local model must not run without storage permission")

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", unexpected_call)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers={"Idempotency-Key": "si03-storage-denied-0001"},
    )
    assert response.status_code == 403
    assert "storage permission" in response.json()["detail"].lower()
    assert client.get("/api/v1/knowledge").json() == []


def test_episode_analysis_idempotency_hash_tracks_strategy_permission(
    client, chatgpt_zip, monkeypatch
) -> None:
    from mosaic.semantic.contracts import EpisodeAnalysisSubmission

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    calls = {"count": 0}

    async def fake_analyse(settings, prompt):
        calls["count"] += 1
        return EpisodeAnalysisSubmission(episode_summary="A minimal semantic result.")

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    url = f"/api/v1/conversations/{conversation_id}/episodes/1/analysis"
    headers = {"Idempotency-Key": "si03-strategy-config-0001"}
    first = client.post(url, headers=headers)
    assert first.status_code == 200, first.text

    updated = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={
            "allow_store": True,
            "allow_index": True,
            "allow_attachment_index": False,
            "allow_derive": True,
            "allow_strategy_analysis": False,
            "allow_cross_provider_transfer": False,
        },
    )
    assert updated.status_code == 200

    replay = client.post(url, headers=headers)
    assert replay.status_code == 409
    assert "different episode input" in replay.json()["detail"].lower()
    assert calls["count"] == 1


def test_episode_analysis_cors_allows_idempotency_header(client) -> None:
    response = client.options(
        "/api/v1/conversations/example/episodes/1/analysis",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "idempotency-key",
        },
    )
    assert response.status_code == 200
    allowed_headers = response.headers.get("access-control-allow-headers", "").lower()
    assert "idempotency-key" in allowed_headers

def _set_current_attachment_extractor(client, conversation_id: str, version: str) -> None:
    import json

    database = client.app.state.database
    workspace_id = client.app.state.workspace_id
    with database.transaction() as connection:
        source = connection.execute(
            """SELECT s.id,s.metadata_json
               FROM source_artifacts s
               JOIN conversations c ON c.source_artifact_id=s.id
               WHERE c.id=? AND c.workspace_id=?""",
            (conversation_id, workspace_id),
        ).fetchone()
        assert source is not None
        metadata = json.loads(source["metadata_json"])
        metadata["attachment_extraction"] = {
            "extractor_name": "fixture-extractor",
            "extractor_version": version,
        }
        connection.execute(
            "UPDATE source_artifacts SET metadata_json=? WHERE id=?",
            (json.dumps(metadata), source["id"]),
        )


def _seed_attachment_text(
    client,
    conversation_id: str,
    message_id: str,
    *,
    asset_id: str,
    extraction_id: str,
    extracted_text: str,
    extractor_version: str = "fixture-v1",
    original_name: str = "notes.txt",
) -> None:
    import hashlib

    database = client.app.state.database
    workspace_id = client.app.state.workspace_id
    now = "2026-12-26T00:00:00+00:00"
    payload_hash = hashlib.sha256(asset_id.encode("utf-8")).hexdigest()
    text_hash = hashlib.sha256(extracted_text.encode("utf-8")).hexdigest()
    reference_key = hashlib.sha256(
        f"{conversation_id}:{message_id}:{asset_id}".encode("utf-8")
    ).hexdigest()
    with database.transaction() as connection:
        source = connection.execute(
            """SELECT source_artifact_id FROM conversations
               WHERE id=? AND workspace_id=?""",
            (conversation_id, workspace_id),
        ).fetchone()
        assert source is not None
        source_artifact_id = str(source["source_artifact_id"])
        connection.execute(
            """INSERT INTO attachment_assets(
                id,workspace_id,source_artifact_id,archive_path,asset_key,
                original_name,extension,byte_size,sha256,zip_crc32,
                catalog_version,catalogued_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                asset_id, workspace_id, source_artifact_id,
                f"{asset_id}.dat", f"{asset_id}.dat", original_name, ".txt",
                len(extracted_text.encode("utf-8")), payload_hash, 0,
                "fixture-catalog-v1", now,
            ),
        )
        connection.execute(
            """INSERT INTO attachment_extractions(
                id,workspace_id,sha256,effective_extension,extractor_name,
                extractor_version,extraction_status,extracted_text,text_sha256,
                character_count,is_truncated,error_code,metadata_json,extracted_at
            ) VALUES (?,?,?,?,?,?,'extracted',?,?,?,0,NULL,'{}',?)""",
            (
                extraction_id, workspace_id, payload_hash, ".txt",
                "fixture-extractor", extractor_version, extracted_text,
                text_hash, len(extracted_text), now,
            ),
        )
        connection.execute(
            """INSERT INTO attachment_asset_extractions(
                id,workspace_id,source_artifact_id,asset_id,extraction_id,
                extractor_version,effective_extension,linked_at
            ) VALUES (?,?,?,?,?,?,?,?)""",
            (
                f"link-{asset_id}", workspace_id, source_artifact_id,
                asset_id, extraction_id, extractor_version, ".txt", now,
            ),
        )
        connection.execute(
            """INSERT INTO attachment_references(
                id,workspace_id,source_artifact_id,reference_key,reference_type,
                asset_id,metadata_id,conversation_id,message_id,
                provider_conversation_id,provider_message_id,archive_entry_path,
                raw_reference,normalized_asset_key,asset_resolution_status,
                message_resolution_status,resolver_version,evidence_json,created_at
            ) VALUES (?,?,?,?,'message_pointer',?,NULL,?,?,?,?,?,?,?,
                      'resolved','resolved','fixture-resolver-v1','{}',?)""",
            (
                f"reference-{asset_id}", workspace_id, source_artifact_id,
                reference_key, asset_id, conversation_id, message_id,
                "conv-1", message_id, f"{asset_id}.dat", asset_id,
                f"{asset_id}.dat", now,
            ),
        )


def _enable_episode_semantics(client, *, attachment_index: bool = False) -> None:
    response = client.put(
        "/api/v1/settings/providers/chatgpt/permissions",
        json={
            "allow_store": True,
            "allow_index": True,
            "allow_attachment_index": attachment_index,
            "allow_derive": True,
            "allow_strategy_analysis": True,
            "allow_cross_provider_transfer": False,
        },
    )
    assert response.status_code == 200, response.text


def test_episode_preview_uses_only_current_episode_attachment_text_without_index_permission(
    client, chatgpt_zip, monkeypatch
) -> None:
    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episodes = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"]
    first_user_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episodes[0]["message_ids"] and item["role"] == "user"
    )
    later_user_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episodes[1]["message_ids"] and item["role"] == "user"
    )
    secret = "ghp_" + "A" * 36
    _seed_attachment_text(
        client, conversation_id, first_user_id,
        asset_id="asset-current", extraction_id="extract-current",
        extracted_text=f"Current attachment evidence: WAL means write-ahead logging. Token {secret}",
        original_name="current-notes.txt",
    )
    _seed_attachment_text(
        client, conversation_id, first_user_id,
        asset_id="asset-stale", extraction_id="extract-stale",
        extracted_text="STALE_EXTRACTOR_TEXT",
        extractor_version="fixture-v0",
        original_name="stale-notes.txt",
    )
    _seed_attachment_text(
        client, conversation_id, later_user_id,
        asset_id="asset-other-episode", extraction_id="extract-other-episode",
        extracted_text="OTHER_EPISODE_ATTACHMENT_TEXT",
        original_name="later-notes.txt",
    )
    _set_current_attachment_extractor(client, conversation_id, "fixture-v1")
    _enable_episode_semantics(client, attachment_index=False)

    async def fake_analyse(settings, prompt):
        assert "Current attachment evidence: WAL means write-ahead logging." in prompt
        assert secret not in prompt
        assert "[REDACTED:github_token]" in prompt
        assert "STALE_EXTRACTOR_TEXT" not in prompt
        assert "OTHER_EPISODE_ATTACHMENT_TEXT" not in prompt
        assert "asset-current" in prompt
        assert "extract-current" in prompt
        return __import__(
            "mosaic.semantic.contracts", fromlist=["EpisodeAnalysisSubmission"]
        ).EpisodeAnalysisSubmission(episode_summary="The episode contains one linked document.")

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis-preview"
    )
    assert response.status_code == 200, response.text
    report = response.json()["redaction_report"]
    assert report["attachment_count"] == 1
    assert report["attachment_redactions_count"] == 1
    assert report["attachment_source_report"]["included_asset_count"] == 1
    assert report["attachment_source_report"]["excluded_reference_count"] == 1


def test_episode_analysis_persists_exact_attachment_evidence(client, chatgpt_zip, monkeypatch) -> None:
    from mosaic.semantic.contracts import (
        EpisodeAnalysisSubmission,
        EvidenceReference,
        SemanticAssertion,
    )

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episode = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"][0]
    user_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episode["message_ids"] and item["role"] == "user"
    )
    assistant_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episode["message_ids"] and item["role"] == "assistant"
    )
    _seed_attachment_text(
        client, conversation_id, user_message_id,
        asset_id="asset-cited", extraction_id="extract-cited",
        extracted_text="The attached glossary defines WAL as write-ahead logging.",
    )
    _set_current_attachment_extractor(client, conversation_id, "fixture-v1")

    async def fake_analyse(settings, prompt):
        assert "write-ahead logging" in prompt
        return EpisodeAnalysisSubmission(
            episode_summary="The assistant uses the attached glossary.",
            assertions=[SemanticAssertion(
                assertion_text="The glossary defines WAL.",
                speaker_role="assistant",
                speech_act="reported",
                evidence=[
                    EvidenceReference(
                        source_type="message",
                        message_id=assistant_message_id,
                        stance="context_only",
                    ),
                    EvidenceReference(
                        source_type="attachment_text",
                        attachment_asset_id="asset-cited",
                        attachment_extraction_id="extract-cited",
                        exact_span="write-ahead logging",
                        stance="supports",
                    ),
                ],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers={"Idempotency-Key": "si04-attachment-save-0001"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["semantic_evidence_count"] == 2

    with client.app.state.database.connect() as connection:
        evidence = connection.execute(
            """SELECT e.source_type,e.attachment_link_id,e.exact_span,
                      l.asset_id,l.extraction_id
               FROM semantic_observation_evidence e
               LEFT JOIN attachment_asset_extractions l ON l.id=e.attachment_link_id
               JOIN semantic_observations o ON o.id=e.semantic_observation_id
               WHERE o.semantic_run_id=? AND e.source_type='attachment_text'""",
            (response.json()["semantic_run_id"],),
        ).fetchone()
    assert evidence is not None
    assert evidence["attachment_link_id"] == "link-asset-cited"
    assert evidence["asset_id"] == "asset-cited"
    assert evidence["extraction_id"] == "extract-cited"
    assert evidence["exact_span"] == "write-ahead logging"


def test_episode_analysis_rejects_attachment_from_another_episode(client, chatgpt_zip, monkeypatch) -> None:
    from mosaic.semantic.contracts import EpisodeAnalysisSubmission, EvidenceReference, SemanticAssertion

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episodes = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"]
    assistant_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episodes[0]["message_ids"] and item["role"] == "assistant"
    )
    later_user_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episodes[1]["message_ids"] and item["role"] == "user"
    )
    _seed_attachment_text(
        client, conversation_id, later_user_id,
        asset_id="asset-wrong-episode", extraction_id="extract-wrong-episode",
        extracted_text="Wrong episode source text.",
    )
    _set_current_attachment_extractor(client, conversation_id, "fixture-v1")

    async def fake_analyse(settings, prompt):
        return EpisodeAnalysisSubmission(
            episode_summary="Fabricated cross-episode evidence.",
            assertions=[SemanticAssertion(
                assertion_text="This must be rejected.",
                speaker_role="assistant",
                speech_act="reported",
                evidence=[
                    EvidenceReference(
                        source_type="message",
                        message_id=assistant_message_id,
                    ),
                    EvidenceReference(
                        source_type="attachment_text",
                        attachment_asset_id="asset-wrong-episode",
                        attachment_extraction_id="extract-wrong-episode",
                        exact_span="Wrong episode source text.",
                    ),
                ],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers={"Idempotency-Key": "si04-wrong-episode-0001"},
    )
    assert response.status_code == 422
    assert "selected episode" in response.json()["detail"].lower()
    with client.app.state.database.connect() as connection:
        count = connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0]
    assert count == 0


def test_episode_analysis_rejects_stale_attachment_extractor_version(client, chatgpt_zip, monkeypatch) -> None:
    from mosaic.semantic.contracts import EpisodeAnalysisSubmission, EvidenceReference, SemanticAssertion

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episode = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"][0]
    user_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episode["message_ids"] and item["role"] == "user"
    )
    assistant_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episode["message_ids"] and item["role"] == "assistant"
    )
    _seed_attachment_text(
        client, conversation_id, user_message_id,
        asset_id="asset-stale-only", extraction_id="extract-stale-only",
        extracted_text="Stale extraction text.",
        extractor_version="fixture-v0",
    )
    _set_current_attachment_extractor(client, conversation_id, "fixture-v1")

    async def fake_analyse(settings, prompt):
        assert "Stale extraction text." not in prompt
        return EpisodeAnalysisSubmission(
            episode_summary="Stale evidence must not be accepted.",
            assertions=[SemanticAssertion(
                assertion_text="Cites a stale extraction.",
                speaker_role="assistant",
                speech_act="reported",
                evidence=[
                    EvidenceReference(source_type="message", message_id=assistant_message_id),
                    EvidenceReference(
                        source_type="attachment_text",
                        attachment_asset_id="asset-stale-only",
                        attachment_extraction_id="extract-stale-only",
                        exact_span="Stale extraction text.",
                    ),
                ],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers={"Idempotency-Key": "si04-stale-extractor-0001"},
    )
    assert response.status_code == 422
    assert "current extraction" in response.json()["detail"].lower()


def test_attachment_text_change_invalidates_episode_analysis_idempotency(
    client, chatgpt_zip, monkeypatch
) -> None:
    import hashlib

    from mosaic.semantic.contracts import EpisodeAnalysisSubmission

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episode = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"][0]
    user_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episode["message_ids"] and item["role"] == "user"
    )
    _seed_attachment_text(
        client, conversation_id, user_message_id,
        asset_id="asset-hash", extraction_id="extract-hash",
        extracted_text="Initial attachment content.",
    )
    _set_current_attachment_extractor(client, conversation_id, "fixture-v1")
    calls = {"count": 0}

    async def fake_analyse(settings, prompt):
        calls["count"] += 1
        return EpisodeAnalysisSubmission(episode_summary="A run tied to attachment input.")

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    url = f"/api/v1/conversations/{conversation_id}/episodes/1/analysis"
    headers = {"Idempotency-Key": "si04-attachment-hash-0001"}
    first = client.post(url, headers=headers)
    assert first.status_code == 200, first.text

    replacement_text = "Attachment content changed after the first run."
    text_hash = hashlib.sha256(replacement_text.encode("utf-8")).hexdigest()
    with client.app.state.database.transaction() as connection:
        connection.execute(
            """UPDATE attachment_extractions
               SET extracted_text=?,text_sha256=?,character_count=?
               WHERE id='extract-hash'""",
            (replacement_text, text_hash, len(replacement_text)),
        )
    replay = client.post(url, headers=headers)
    assert replay.status_code == 409
    assert "different episode input" in replay.json()["detail"].lower()
    assert calls["count"] == 1


def test_episode_analysis_rechecks_attachment_episode_link_inside_persistence_transaction(
    client, chatgpt_zip, monkeypatch
) -> None:
    from mosaic.semantic.contracts import EpisodeAnalysisSubmission, EvidenceReference, SemanticAssertion

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episodes = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"]
    user_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episodes[0]["message_ids"] and item["role"] == "user"
    )
    assistant_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episodes[0]["message_ids"] and item["role"] == "assistant"
    )
    later_user_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episodes[1]["message_ids"] and item["role"] == "user"
    )
    _seed_attachment_text(
        client, conversation_id, user_message_id,
        asset_id="asset-toc-tou", extraction_id="extract-toc-tou",
        extracted_text="Current attachment evidence text.",
    )
    _set_current_attachment_extractor(client, conversation_id, "fixture-v1")

    async def fake_analyse(settings, prompt):
        with client.app.state.database.transaction() as connection:
            connection.execute(
                "UPDATE attachment_references SET message_id=? WHERE asset_id=?",
                (later_user_id, "asset-toc-tou"),
            )
        return EpisodeAnalysisSubmission(
            episode_summary="The source relationship changes while analysis runs.",
            assertions=[SemanticAssertion(
                assertion_text="Cites the attachment.",
                speaker_role="assistant",
                speech_act="reported",
                evidence=[
                    EvidenceReference(source_type="message", message_id=assistant_message_id),
                    EvidenceReference(
                        source_type="attachment_text",
                        attachment_asset_id="asset-toc-tou",
                        attachment_extraction_id="extract-toc-tou",
                        exact_span="Current attachment evidence text.",
                    ),
                ],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers={"Idempotency-Key": "si04-toc-tou-0001"},
    )
    assert response.status_code == 422
    assert "does not resolve" in response.json()["detail"].lower()
    with client.app.state.database.connect() as connection:
        count = connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0]
    assert count == 0

def test_episode_analysis_rechecks_attachment_text_hash_inside_persistence_transaction(
    client, chatgpt_zip, monkeypatch
) -> None:
    import hashlib

    from mosaic.semantic.contracts import EpisodeAnalysisSubmission, EvidenceReference, SemanticAssertion

    _import_zip(client, chatgpt_zip)
    conversation_id = client.get("/api/v1/conversations").json()[0]["id"]
    conversation = client.get(f"/api/v1/conversations/{conversation_id}").json()
    episode = client.get(f"/api/v1/conversations/{conversation_id}/report").json()["episodes"][0]
    user_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episode["message_ids"] and item["role"] == "user"
    )
    assistant_message_id = next(
        item["id"] for item in conversation["messages"]
        if item["id"] in episode["message_ids"] and item["role"] == "assistant"
    )
    _seed_attachment_text(
        client, conversation_id, user_message_id,
        asset_id="asset-text-race", extraction_id="extract-text-race",
        extracted_text="The source document says transaction isolation.",
    )
    _set_current_attachment_extractor(client, conversation_id, "fixture-v1")

    async def fake_analyse(settings, prompt):
        replacement_text = (
            "The source document says transaction isolation. It changed during analysis."
        )
        text_hash = hashlib.sha256(replacement_text.encode("utf-8")).hexdigest()
        with client.app.state.database.transaction() as connection:
            connection.execute(
                """UPDATE attachment_extractions
                   SET extracted_text=?,text_sha256=?,character_count=?
                   WHERE id='extract-text-race'""",
                (replacement_text, text_hash, len(replacement_text)),
            )
        return EpisodeAnalysisSubmission(
            episode_summary="The attachment changes while model inference is running.",
            assertions=[SemanticAssertion(
                assertion_text="The attachment defines transaction isolation.",
                speaker_role="assistant",
                speech_act="reported",
                evidence=[
                    EvidenceReference(source_type="message", message_id=assistant_message_id),
                    EvidenceReference(
                        source_type="attachment_text",
                        attachment_asset_id="asset-text-race",
                        attachment_extraction_id="extract-text-race",
                        exact_span="transaction isolation",
                    ),
                ],
            )],
        )

    monkeypatch.setattr("mosaic.api.analyse_episode_with_ollama", fake_analyse)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/episodes/1/analysis",
        headers={"Idempotency-Key": "si04-text-race-0001"},
    )
    assert response.status_code == 422
    assert "changed while semantic analysis was running" in response.json()["detail"].lower()
    with client.app.state.database.connect() as connection:
        count = connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0]
    assert count == 0
