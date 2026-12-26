-- Persist validated episode analyses as versioned runs and attributed observations.
-- Knowledge remains in knowledge_items; interaction/assertion/reasoning/decision
-- observations remain distinct and point to the exact supporting source records.

CREATE TABLE IF NOT EXISTS semantic_runs (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
    idempotency_key TEXT NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 128),
    schema_version TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    segmentation_version TEXT NOT NULL,
    extractor_provider TEXT NOT NULL,
    model_label TEXT NOT NULL DEFAULT 'unknown',
    model_version TEXT NOT NULL DEFAULT 'unknown',
    input_hash TEXT NOT NULL CHECK (length(input_hash) = 64),
    output_hash TEXT NOT NULL CHECK (length(output_hash) = 64),
    output_json TEXT NOT NULL CHECK (json_valid(output_json)),
    redaction_report_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(redaction_report_json)),
    validation_report_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(validation_report_json)),
    status TEXT NOT NULL DEFAULT 'completed'
        CHECK (status IN ('completed','superseded')),
    created_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    UNIQUE(workspace_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_semantic_runs_conversation
    ON semantic_runs(workspace_id, conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_semantic_runs_episode
    ON semantic_runs(episode_id, created_at);

ALTER TABLE knowledge_items
    ADD COLUMN semantic_run_id TEXT REFERENCES semantic_runs(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_knowledge_semantic_run
    ON knowledge_items(semantic_run_id);

CREATE TABLE IF NOT EXISTS semantic_observations (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
    semantic_run_id TEXT NOT NULL REFERENCES semantic_runs(id) ON DELETE CASCADE,
    observation_type TEXT NOT NULL
        CHECK (observation_type IN ('interaction','assertion','reasoning','decision')),
    actor_role TEXT NOT NULL
        CHECK (actor_role IN ('system','developer','user','assistant','tool','unknown')),
    event_type TEXT
        CHECK (event_type IS NULL OR event_type IN (
            'question','request','response','clarification','correction','challenge',
            'acceptance','rejection','decision','attempt','result','reflection','other'
        )),
    question_category TEXT
        CHECK (question_category IS NULL OR question_category IN (
            'factual','conceptual','procedural','analytical','comparative','diagnostic',
            'evaluative','exploratory','metacognitive','creative','other'
        )),
    speech_act TEXT
        CHECK (speech_act IS NULL OR speech_act IN (
            'asserted','proposed','assumed','questioned','denied','conditional','reported','uncertain'
        )),
    reasoning_behavior TEXT
        CHECK (reasoning_behavior IS NULL OR reasoning_behavior IN (
            'problem_decomposition','objective_clarification','constraint_identification',
            'alternative_generation','comparison','assumption_identification','evidence_seeking',
            'causal_analysis','abstraction','generalisation','counterexample_search',
            'verification','correction','synthesis','revision','other'
        )),
    decision_state TEXT
        CHECK (decision_state IS NULL OR decision_state IN (
            'proposed','accepted_explicitly','rejected_explicitly','superseded_explicitly','unresolved'
        )),
    outcome_assessment TEXT
        CHECK (outcome_assessment IS NULL OR outcome_assessment IN (
            'effective_observed','ineffective_observed','mixed_or_contextual','not_assessed'
        )),
    interpretation_class TEXT NOT NULL
        CHECK (interpretation_class IN ('explicit','inferred')),
    content_text TEXT NOT NULL,
    intent TEXT NOT NULL DEFAULT '',
    properties_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(properties_json)),
    review_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (review_status IN ('candidate','user_confirmed','rejected','withdrawn')),
    created_at TEXT NOT NULL,
    CHECK (
        (observation_type='interaction' AND event_type IS NOT NULL
            AND speech_act IS NULL AND reasoning_behavior IS NULL AND decision_state IS NULL)
        OR
        (observation_type='assertion' AND speech_act IS NOT NULL
            AND event_type IS NULL AND reasoning_behavior IS NULL AND decision_state IS NULL)
        OR
        (observation_type='reasoning' AND reasoning_behavior IS NOT NULL
            AND event_type IS NULL AND speech_act IS NULL AND decision_state IS NULL)
        OR
        (observation_type='decision' AND decision_state IS NOT NULL
            AND event_type IS NULL AND speech_act IS NULL AND reasoning_behavior IS NULL)
    ),
    CHECK (question_category IS NULL OR (observation_type='interaction' AND event_type IN ('question','request','clarification'))),
    CHECK (outcome_assessment IS NULL OR observation_type='reasoning')
);

CREATE INDEX IF NOT EXISTS idx_semantic_observations_run
    ON semantic_observations(semantic_run_id, observation_type);
CREATE INDEX IF NOT EXISTS idx_semantic_observations_conversation
    ON semantic_observations(workspace_id, conversation_id, observation_type, created_at);
CREATE INDEX IF NOT EXISTS idx_semantic_observations_episode
    ON semantic_observations(episode_id, created_at);

CREATE TABLE IF NOT EXISTS semantic_observation_evidence (
    id TEXT PRIMARY KEY,
    semantic_observation_id TEXT NOT NULL
        REFERENCES semantic_observations(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL
        CHECK (source_type IN ('message','attachment_text','experiment_result')),
    stance TEXT NOT NULL
        CHECK (stance IN ('supports','challenges','qualifies','context_only')),
    message_id TEXT REFERENCES messages(id) ON DELETE CASCADE,
    attachment_link_id TEXT REFERENCES attachment_asset_extractions(id) ON DELETE CASCADE,
    experiment_run_id TEXT REFERENCES experiment_runs(id) ON DELETE CASCADE,
    exact_span TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (
        (source_type='message' AND message_id IS NOT NULL
            AND attachment_link_id IS NULL AND experiment_run_id IS NULL)
        OR
        (source_type='attachment_text' AND message_id IS NULL
            AND attachment_link_id IS NOT NULL AND experiment_run_id IS NULL)
        OR
        (source_type='experiment_result' AND message_id IS NULL
            AND attachment_link_id IS NULL AND experiment_run_id IS NOT NULL
            AND exact_span IS NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_semantic_evidence_observation
    ON semantic_observation_evidence(semantic_observation_id);
CREATE INDEX IF NOT EXISTS idx_semantic_evidence_message
    ON semantic_observation_evidence(message_id);
CREATE INDEX IF NOT EXISTS idx_semantic_evidence_attachment
    ON semantic_observation_evidence(attachment_link_id);
CREATE INDEX IF NOT EXISTS idx_semantic_evidence_experiment
    ON semantic_observation_evidence(experiment_run_id);

-- Prevent a semantic run from claiming an episode/conversation/workspace combination
-- that does not exist in the canonical source layer.
CREATE TRIGGER IF NOT EXISTS semantic_runs_source_guard
BEFORE INSERT ON semantic_runs
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM episodes ep
        JOIN conversations c ON c.id=ep.conversation_id
        WHERE ep.id=NEW.episode_id
          AND ep.conversation_id=NEW.conversation_id
          AND c.workspace_id=NEW.workspace_id
    ) THEN RAISE(ABORT, 'semantic run source does not match its episode and workspace') END;
END;

CREATE TRIGGER IF NOT EXISTS semantic_observations_source_guard
BEFORE INSERT ON semantic_observations
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM episodes ep
        JOIN conversations c ON c.id=ep.conversation_id
        JOIN semantic_runs sr ON sr.id=NEW.semantic_run_id
        WHERE ep.id=NEW.episode_id
          AND ep.conversation_id=NEW.conversation_id
          AND c.workspace_id=NEW.workspace_id
          AND sr.workspace_id=NEW.workspace_id
          AND sr.conversation_id=NEW.conversation_id
          AND sr.episode_id=NEW.episode_id
    ) THEN RAISE(ABORT, 'semantic observation source does not match its run and episode') END;
END;

-- Evidence must belong to the same conversation/workspace as its observation.
-- Attachment evidence must resolve through the same source artifact as the conversation.
CREATE TRIGGER IF NOT EXISTS semantic_evidence_source_guard
BEFORE INSERT ON semantic_observation_evidence
BEGIN
    SELECT CASE WHEN NEW.source_type='message' AND NOT EXISTS (
        SELECT 1
        FROM semantic_observations so
        JOIN messages m ON m.id=NEW.message_id
        WHERE so.id=NEW.semantic_observation_id
          AND m.conversation_id=so.conversation_id
    ) THEN RAISE(ABORT, 'semantic message evidence belongs to another conversation') END;

    SELECT CASE WHEN NEW.source_type='attachment_text' AND NOT EXISTS (
        SELECT 1
        FROM semantic_observations so
        JOIN conversations c ON c.id=so.conversation_id
        JOIN attachment_asset_extractions l ON l.id=NEW.attachment_link_id
        WHERE so.id=NEW.semantic_observation_id
          AND l.workspace_id=so.workspace_id
          AND l.source_artifact_id=c.source_artifact_id
    ) THEN RAISE(ABORT, 'semantic attachment evidence belongs to another source artifact') END;

    SELECT CASE WHEN NEW.source_type='experiment_result' AND NOT EXISTS (
        SELECT 1
        FROM semantic_observations so
        JOIN experiment_runs er ON er.id=NEW.experiment_run_id
        JOIN experiments e ON e.id=er.experiment_id
        WHERE so.id=NEW.semantic_observation_id
          AND e.workspace_id=so.workspace_id
    ) THEN RAISE(ABORT, 'semantic experiment evidence belongs to another workspace') END;
END;
