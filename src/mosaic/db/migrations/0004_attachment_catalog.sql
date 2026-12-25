-- Catalog attachment binaries and their export-provided library metadata.
-- Payload bytes remain in the immutable source ZIP; this migration stores inventory
-- and provenance only. Message relationships and text extraction are later slices.

CREATE TABLE IF NOT EXISTS attachment_assets (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source_artifact_id TEXT NOT NULL REFERENCES source_artifacts(id) ON DELETE CASCADE,
    archive_path TEXT NOT NULL,
    asset_key TEXT NOT NULL,
    original_name TEXT,
    extension TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    zip_crc32 INTEGER NOT NULL CHECK (zip_crc32 >= 0),
    catalog_version TEXT NOT NULL,
    catalogued_at TEXT NOT NULL,
    UNIQUE(source_artifact_id, archive_path)
);

CREATE INDEX IF NOT EXISTS idx_attachment_assets_source
    ON attachment_assets(source_artifact_id, archive_path);
CREATE INDEX IF NOT EXISTS idx_attachment_assets_hash
    ON attachment_assets(sha256, byte_size);

CREATE TABLE IF NOT EXISTS attachment_metadata (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source_artifact_id TEXT NOT NULL REFERENCES source_artifacts(id) ON DELETE CASCADE,
    record_index INTEGER NOT NULL CHECK (record_index >= 0),
    asset_id TEXT REFERENCES attachment_assets(id) ON DELETE SET NULL,
    provider_file_id TEXT,
    file_name TEXT,
    file_extension TEXT,
    origination_thread_id TEXT,
    origination_message_id TEXT,
    library_artifact_type TEXT,
    content_backing_kind TEXT,
    is_visible INTEGER CHECK (is_visible IS NULL OR is_visible IN (0,1)),
    asset_match_status TEXT NOT NULL
        CHECK (asset_match_status IN ('matched','unmatched','ambiguous')),
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata_json)),
    catalogued_at TEXT NOT NULL,
    UNIQUE(source_artifact_id, record_index)
);

CREATE INDEX IF NOT EXISTS idx_attachment_metadata_asset
    ON attachment_metadata(asset_id);
CREATE INDEX IF NOT EXISTS idx_attachment_metadata_origin_thread
    ON attachment_metadata(source_artifact_id, origination_thread_id);
CREATE INDEX IF NOT EXISTS idx_attachment_metadata_origin_message
    ON attachment_metadata(source_artifact_id, origination_message_id);
