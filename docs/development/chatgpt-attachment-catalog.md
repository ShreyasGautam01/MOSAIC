# ChatGPT attachment inventory

This slice adds an inventory of physical attachment payloads and the export-provided
library_files.json metadata for an already imported ChatGPT archive.

## What it stores

- One attachment_assets row for each physical .dat entry in the retained ZIP.
- A SHA-256 checksum, uncompressed byte size, ZIP CRC32, archive-relative path,
  export-mapped original filename (when unambiguous), and filename extension.
- One attachment_metadata row for each valid object in library_files.json,
  including file ID/name/extension, artifact and backing kinds, visibility, and
  origination thread/message IDs.
- A conservative link between a library record and a physical archive asset when
  its provider file ID or exact mapped filename identifies exactly one asset.

The original ZIP remains the only storage location for attachment payload bytes. The
catalog does not extract, copy, render, index, OCR, transcribe, or execute attachments.
Checksums are computed by streaming each .dat entry in bounded chunks.

## Run it

Set the data directory in the current PowerShell session, then use the source artifact
ID printed by mosaic-import-chatgpt:

~~~powershell
$env:MOSAIC_DATA_DIR = "D:\MOSAIC\data"

.\.venv\Scripts\mosaic-catalog-chatgpt-attachments.exe "YOUR-SOURCE-ARTIFACT-ID" --confirm-catalog
~~~

By default, at most 2,048 MiB of attachment payload bytes are hashed. To increase this
budget after reviewing the inventory and available disk/CPU time, pass
--hash-budget-mib N. The operation reads the retained ZIP and verifies its SHA-256
against the source-artifact record before cataloguing.

## Matching semantics

A library record is marked matched only when its file ID or exact mapped filename
resolves to one physical archive entry. It is marked ambiguous when a key resolves
to multiple physical entries, and unmatched when no physical entry can be identified.
Ambiguous and unmatched records are retained as metadata; they are not discarded or
guessed into a relationship.

This matching is between export library metadata and physical archive entries.
The next step, relationship recovery, separately compares message pointers and library
origination IDs to imported conversations/messages while keeping unresolved cases explicit.
See [ChatGPT attachment relationship recovery](chatgpt-attachment-relationships.md).

## Re-running

Cataloguing is idempotent for a given source artifact. Re-running the command updates
the same rows rather than creating duplicate asset or metadata records. The source
archive is verified before every run, and catalog rows are committed together in one
SQLite transaction. An interrupted run leaves no partially committed catalog.

## Current boundaries

- Only ChatGPT ZIP archives with the existing export structure are supported.
- Physical attachment discovery currently inventories .dat entries.
- Payload bytes remain archive-backed; there is no standalone blob store yet.
- Message/conversation relationships are stored by the separate
  [relationship recovery](chatgpt-attachment-relationships.md) resolver.
- Bounded local text extraction is available for supported document formats through
  [ChatGPT attachment text extraction](chatgpt-attachment-extraction.md). Search indexing,
  OCR and audio/video transcription remain separate work.
