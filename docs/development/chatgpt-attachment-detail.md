# Attachment details and provenance

Opening an attachment search result calls GET /api/v1/attachments/{asset_id}. The route
is workspace-scoped and does not return assets belonging to deleted source artifacts.

The detail view combines distinct evidence layers:

- **Physical asset:** archive-relative ZIP path, mapped original filename, extension,
  byte size, SHA-256 and catalog version.
- **Text extraction:** most recent extraction result, parser/version, status, text,
  character count, truncation flag and safe parser metadata.
- **Library metadata:** provider file ID/name/type, visibility, origination thread and
  message IDs, plus the export's allowlisted metadata.
- **Recovered references:** each message pointer or library-origin record, raw source
  token, independent asset/message resolution statuses, and linked conversation/message
  context when an unambiguous join was established.

An unresolved or ambiguous reference remains visible as such. The detail view does not
promote an inferred link to a confirmed one. A linked conversation can be opened directly
from the reference card.

The endpoint returns extracted text stored in MOSAIC, not binary attachment bytes. This
slice has no original-file download, preview, OCR or media playback.
