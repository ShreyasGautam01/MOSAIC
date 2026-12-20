-- Explicit attachment evidence links from message pointers and library-origin metadata.
-- Asset and message resolution are stored independently so a partial match is not hidden.

CREATE TABLE IF NOT EXISTS attachment_references (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source_artifact_id TEXT NOT NULL REFERENCES source_artifacts(id) ON DELETE CASCADE,
    reference_key TEXT NOT NULL CHECK (length(reference_key) = 64),
    reference_type TEXT NOT NULL
        CHECK (reference_type IN ('message_pointer','library_origin')),
    asset_id TEXT REFERENCES attachment_assets(id) ON DELETE SET NULL,
    metadata_id TEXT REFERENCES attachment_metadata(id) ON DELETE SET NULL,
    conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
    message_id TEXT REFERENCES messages(id) ON DELETE SET NULL,
    provider_conversation_id TEXT,
    provider_message_id TEXT,
    archive_entry_path TEXT,
    raw_reference TEXT NOT NULL DEFAULT '',
    normalized_asset_key TEXT,
    asset_resolution_status TEXT NOT NULL
        CHECK (asset_resolution_status IN (
            'resolved','asset_not_found','asset_ambiguous','not_applicable'
        )),
    message_resolution_status TEXT NOT NULL
        CHECK (message_resolution_status IN (
            'resolved','conversation_only','conversation_not_found',
            'conversation_ambiguous','message_not_found','message_ambiguous','not_applicable'
        )),
    resolver_version TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(evidence_json)),
    created_at TEXT NOT NULL,
    UNIQUE(source_artifact_id, reference_key)
);

CREATE INDEX IF NOT EXISTS idx_attachment_references_asset
    ON attachment_references(asset_id);
CREATE INDEX IF NOT EXISTS idx_attachment_references_message
    ON attachment_references(message_id);
CREATE INDEX IF NOT EXISTS idx_attachment_references_conversation
    ON attachment_references(conversation_id);
CREATE INDEX IF NOT EXISTS idx_attachment_references_metadata
    ON attachment_references(metadata_id);
CREATE INDEX IF NOT EXISTS idx_attachment_references_status
    ON attachment_references(source_artifact_id, asset_resolution_status, message_resolution_status);
