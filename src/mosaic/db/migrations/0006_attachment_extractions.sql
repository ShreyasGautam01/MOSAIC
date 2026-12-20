-- Store safe extracted text separately from physical attachment bytes.
-- Identical content in the same workspace shares one extraction record per parser version.

CREATE TABLE IF NOT EXISTS attachment_extractions (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    effective_extension TEXT NOT NULL,
    extractor_name TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    extraction_status TEXT NOT NULL CHECK (extraction_status IN (
        'extracted','truncated','empty','unsupported_type','ambiguous_type',
        'too_large','too_many_pages','encrypted','unsupported_encoding',
        'parser_unavailable','corrupt','failed'
    )),
    extracted_text TEXT NOT NULL DEFAULT '',
    text_sha256 TEXT,
    character_count INTEGER NOT NULL DEFAULT 0 CHECK (character_count >= 0),
    is_truncated INTEGER NOT NULL DEFAULT 0 CHECK (is_truncated IN (0,1)),
    error_code TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata_json)),
    extracted_at TEXT NOT NULL,
    UNIQUE(workspace_id, sha256, effective_extension, extractor_name, extractor_version),
    CHECK (length(extracted_text) <= 120000)
);

CREATE INDEX IF NOT EXISTS idx_attachment_extractions_hash
    ON attachment_extractions(workspace_id, sha256, effective_extension);
CREATE INDEX IF NOT EXISTS idx_attachment_extractions_status
    ON attachment_extractions(workspace_id, extraction_status);

CREATE TABLE IF NOT EXISTS attachment_asset_extractions (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source_artifact_id TEXT NOT NULL REFERENCES source_artifacts(id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES attachment_assets(id) ON DELETE CASCADE,
    extraction_id TEXT NOT NULL REFERENCES attachment_extractions(id) ON DELETE CASCADE,
    extractor_version TEXT NOT NULL,
    effective_extension TEXT NOT NULL,
    linked_at TEXT NOT NULL,
    UNIQUE(source_artifact_id, asset_id, extractor_version)
);

CREATE INDEX IF NOT EXISTS idx_attachment_asset_extractions_asset
    ON attachment_asset_extractions(asset_id, extractor_version);
CREATE INDEX IF NOT EXISTS idx_attachment_asset_extractions_extraction
    ON attachment_asset_extractions(extraction_id);
