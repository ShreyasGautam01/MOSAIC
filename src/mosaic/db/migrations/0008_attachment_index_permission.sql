-- Split attachment full-text indexing from provider-wide message/knowledge indexing.
-- Preserve prior explicit provider-wide consent for existing workspaces.
ALTER TABLE provider_policies
    ADD COLUMN allow_attachment_index INTEGER NOT NULL DEFAULT 0
    CHECK (allow_attachment_index IN (0,1));

UPDATE provider_policies
SET allow_attachment_index = allow_index;

-- Replace the previous triggers, which followed allow_index, with triggers governed
-- exclusively by allow_attachment_index.
DROP TRIGGER IF EXISTS attachment_asset_extractions_ai;
DROP TRIGGER IF EXISTS attachment_asset_extractions_au;
DROP TRIGGER IF EXISTS attachment_asset_extractions_ad;
DROP TRIGGER IF EXISTS provider_policy_attachment_index_au;

-- Optional FTS index for extracted attachment text. Controlled independently from
-- conversation-message and knowledge indexing.

CREATE VIRTUAL TABLE IF NOT EXISTS attachments_fts USING fts5(
    asset_id UNINDEXED,
    source_artifact_id UNINDEXED,
    extraction_id UNINDEXED,
    original_name UNINDEXED,
    extension UNINDEXED,
    content_text,
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS attachment_asset_extractions_ai
AFTER INSERT ON attachment_asset_extractions
WHEN EXISTS (
    SELECT 1
    FROM source_artifacts s
    JOIN provider_policies p
      ON p.workspace_id=s.workspace_id AND p.provider=s.provider
    WHERE s.id=new.source_artifact_id
      AND s.workspace_id=new.workspace_id
      AND s.provider='chatgpt'
      AND p.product='consumer_chat'
      AND p.allow_attachment_index=1
)
BEGIN
    DELETE FROM attachments_fts WHERE asset_id=new.asset_id;
    INSERT INTO attachments_fts(
        asset_id,source_artifact_id,extraction_id,original_name,extension,content_text
    )
    SELECT a.id,s.id,e.id,COALESCE(a.original_name,a.archive_path),
           new.effective_extension,e.extracted_text
    FROM attachment_assets a
    JOIN source_artifacts s ON s.id=a.source_artifact_id
    JOIN attachment_extractions e ON e.id=new.extraction_id
    JOIN provider_policies p
      ON p.workspace_id=s.workspace_id AND p.provider=s.provider
    WHERE a.id=new.asset_id
      AND s.id=new.source_artifact_id
      AND s.workspace_id=new.workspace_id
      AND p.product='consumer_chat'
      AND p.allow_attachment_index=1
      AND e.extraction_status IN ('extracted','truncated')
      AND length(trim(e.extracted_text))>0
      AND NOT EXISTS (
          SELECT 1
          FROM attachment_asset_extractions newer
          WHERE newer.source_artifact_id=new.source_artifact_id
            AND newer.asset_id=new.asset_id
            AND (
                newer.linked_at>new.linked_at
                OR (
                    newer.linked_at=new.linked_at
                    AND newer.extractor_version>new.extractor_version
                )
            )
      );
END;

CREATE TRIGGER IF NOT EXISTS attachment_asset_extractions_au
AFTER UPDATE OF extraction_id,effective_extension,linked_at ON attachment_asset_extractions
BEGIN
    DELETE FROM attachments_fts WHERE asset_id=new.asset_id;
    INSERT INTO attachments_fts(
        asset_id,source_artifact_id,extraction_id,original_name,extension,content_text
    )
    SELECT a.id,s.id,e.id,COALESCE(a.original_name,a.archive_path),
           new.effective_extension,e.extracted_text
    FROM attachment_assets a
    JOIN source_artifacts s ON s.id=a.source_artifact_id
    JOIN attachment_extractions e ON e.id=new.extraction_id
    JOIN provider_policies p
      ON p.workspace_id=s.workspace_id AND p.provider=s.provider
    WHERE a.id=new.asset_id
      AND s.id=new.source_artifact_id
      AND s.workspace_id=new.workspace_id
      AND s.provider='chatgpt'
      AND p.product='consumer_chat'
      AND p.allow_attachment_index=1
      AND e.extraction_status IN ('extracted','truncated')
      AND length(trim(e.extracted_text))>0
      AND NOT EXISTS (
          SELECT 1
          FROM attachment_asset_extractions newer
          WHERE newer.source_artifact_id=new.source_artifact_id
            AND newer.asset_id=new.asset_id
            AND (
                newer.linked_at>new.linked_at
                OR (
                    newer.linked_at=new.linked_at
                    AND newer.extractor_version>new.extractor_version
                )
            )
      );
END;

CREATE TRIGGER IF NOT EXISTS attachment_asset_extractions_ad
AFTER DELETE ON attachment_asset_extractions
BEGIN
    DELETE FROM attachments_fts WHERE asset_id=old.asset_id;
    INSERT INTO attachments_fts(
        asset_id,source_artifact_id,extraction_id,original_name,extension,content_text
    )
    SELECT a.id,s.id,e.id,COALESCE(a.original_name,a.archive_path),
           l.effective_extension,e.extracted_text
    FROM attachment_asset_extractions l
    JOIN attachment_assets a ON a.id=l.asset_id
    JOIN source_artifacts s ON s.id=l.source_artifact_id
    JOIN attachment_extractions e ON e.id=l.extraction_id
    JOIN provider_policies p
      ON p.workspace_id=s.workspace_id AND p.provider=s.provider
    WHERE l.source_artifact_id=old.source_artifact_id
      AND l.asset_id=old.asset_id
      AND s.provider='chatgpt'
      AND p.product='consumer_chat'
      AND p.allow_attachment_index=1
      AND e.extraction_status IN ('extracted','truncated')
      AND length(trim(e.extracted_text))>0
      AND NOT EXISTS (
          SELECT 1
          FROM attachment_asset_extractions newer
          WHERE newer.source_artifact_id=l.source_artifact_id
            AND newer.asset_id=l.asset_id
            AND (
                newer.linked_at>l.linked_at
                OR (
                    newer.linked_at=l.linked_at
                    AND newer.extractor_version>l.extractor_version
                )
            )
      );
END;

-- Keep attachment FTS lifecycle independent from messages_fts and knowledge_fts.
-- Revoking attachment indexing deletes its FTS rows; granting it rebuilds from
-- the latest extraction link for each asset in that workspace/provider.
CREATE TRIGGER IF NOT EXISTS provider_policy_attachment_index_au
AFTER UPDATE OF allow_attachment_index ON provider_policies
WHEN old.allow_attachment_index<>new.allow_attachment_index
BEGIN
    DELETE FROM attachments_fts
    WHERE source_artifact_id IN (
        SELECT id FROM source_artifacts
        WHERE workspace_id=new.workspace_id AND provider=new.provider
    );

    INSERT INTO attachments_fts(
        asset_id,source_artifact_id,extraction_id,original_name,extension,content_text
    )
    SELECT a.id,s.id,e.id,COALESCE(a.original_name,a.archive_path),
           l.effective_extension,e.extracted_text
    FROM attachment_asset_extractions l
    JOIN attachment_assets a ON a.id=l.asset_id
    JOIN source_artifacts s ON s.id=l.source_artifact_id
    JOIN attachment_extractions e ON e.id=l.extraction_id
    WHERE new.allow_attachment_index=1
      AND new.product='consumer_chat'
      AND s.workspace_id=new.workspace_id
      AND s.provider=new.provider
      AND e.extraction_status IN ('extracted','truncated')
      AND length(trim(e.extracted_text))>0
      AND NOT EXISTS (
          SELECT 1
          FROM attachment_asset_extractions newer
          WHERE newer.source_artifact_id=l.source_artifact_id
            AND newer.asset_id=l.asset_id
            AND (
                newer.linked_at>l.linked_at
                OR (
                    newer.linked_at=l.linked_at
                    AND newer.extractor_version>l.extractor_version
                )
            )
      );
END;

-- The previous migration may already have populated this FTS table using allow_index.
-- Clear it before rebuilding under the independent attachment permission to avoid duplicates.
DELETE FROM attachments_fts;

-- Backfill only if allow_attachment_index was already enabled before this migration.
INSERT INTO attachments_fts(
    asset_id,source_artifact_id,extraction_id,original_name,extension,content_text
)
SELECT a.id,s.id,e.id,COALESCE(a.original_name,a.archive_path),
       l.effective_extension,e.extracted_text
FROM attachment_asset_extractions l
JOIN attachment_assets a ON a.id=l.asset_id
JOIN source_artifacts s ON s.id=l.source_artifact_id
JOIN attachment_extractions e ON e.id=l.extraction_id
JOIN provider_policies p
  ON p.workspace_id=s.workspace_id AND p.provider=s.provider
WHERE s.provider='chatgpt'
  AND p.product='consumer_chat'
  AND p.allow_attachment_index=1
  AND e.extraction_status IN ('extracted','truncated')
  AND length(trim(e.extracted_text))>0
  AND NOT EXISTS (
      SELECT 1
      FROM attachment_asset_extractions newer
      WHERE newer.source_artifact_id=l.source_artifact_id
        AND newer.asset_id=l.asset_id
        AND (
            newer.linked_at>l.linked_at
            OR (
                newer.linked_at=l.linked_at
                AND newer.extractor_version>l.extractor_version
            )
        )
  );

