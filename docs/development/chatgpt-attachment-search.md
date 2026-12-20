# ChatGPT attachment search

Attachment text extraction does not automatically make text searchable. This milestone
adds a separate SQLite FTS5 index for text extracted from supported attachment formats.

## Permission model

The index is controlled by the existing ChatGPT provider allow_index permission. It is
disabled by default. When enabled, SQLite indexes extracted/truncated attachment text;
when disabled, the attachment FTS rows are deleted. Re-enabling the permission rebuilds
the attachment index from existing extraction records.

**Important:** allow_index is provider-wide. Enabling it also activates MOSAIC's existing
message and knowledge full-text indexing for ChatGPT, not only attachment indexing.
It does not enable semantic analysis, embeddings, model training or cross-provider transfer.

Set the permission explicitly using the local API:

~~~powershell
$body = @{
  allow_store = $true
  allow_index = $true
  allow_derive = $false
  allow_strategy_analysis = $false
  allow_cross_provider_transfer = $false
} | ConvertTo-Json

Invoke-RestMethod -Method Put `
  -Uri 'http://127.0.0.1:8000/api/v1/settings/providers/chatgpt/permissions' `
  -ContentType 'application/json' `
  -Body $body
~~~

The API is loopback-only; start MOSAIC locally before running the request. Use the
existing provider-settings endpoint to inspect the current flags.

## Search

After indexing permission is enabled, query:

~~~powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/search/attachments?q=quantum+eigenvalues&limit=20'
~~~

The endpoint returns the attachment asset ID, source artifact ID, source filename,
attachment filename/type, archive path, byte size, a short text excerpt and FTS rank.
It is workspace-scoped and limits results to 1-100.

## Index contents and lifecycle

- Only extraction statuses extracted and truncated with non-empty text are indexed.
- Each physical asset is a separate search result even when binary content is shared.
- The latest extraction policy/version for an asset is used.
- The index contains extracted text only; original binary payloads remain in the source ZIP.
- No OCR, image/audio/video processing, embeddings, or semantic ranking is performed.
- Permission triggers delete the ChatGPT attachment FTS rows on revocation and rebuild
  them when indexing is enabled again.
- Search checks allow_index again at query time so a stale index cannot be returned
  when permission is disabled.

FTS5 uses token-based lexical matching. A query with multiple terms requires all terms,
matching the existing message and knowledge search convention.


## Desktop application

The Conversations workspace has separate **Messages** and **Attachments** search modes.
The Settings workspace exposes the ChatGPT full-text indexing permission. It is disabled
by default. Switching it on affects all ChatGPT sources in the workspace: original
conversation messages, searchable knowledge text, and extracted attachment text.
Switching it off removes the corresponding ChatGPT FTS rows.

The attachment mode reports the filename, type, size, source archive and an extracted-text
excerpt. It does not expose a binary download or preview in this slice.
