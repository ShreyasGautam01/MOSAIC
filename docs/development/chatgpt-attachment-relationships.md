# ChatGPT attachment relationship recovery

This slice turns the retained export's attachment pointers and library-origin IDs into
explicit database relationship records. It uses only the original archive JSON, the
attachment catalog, and already imported conversation/message rows.

## Relationship sources

- **Message pointers** come from attachment-bearing fields in raw message content and
  message metadata (for example asset pointers and attachment file IDs). Each occurrence
  records its JSON field path and source conversation/message identifiers.
- **Library origins** come from origination_thread_id and origination_message_id in
  library_files.json. They are separate evidence records from message-pointer references.

## Resolution rules

Asset resolution and message resolution are independent. A pointer can identify an asset
even when its message cannot be matched; a message can be identified while its asset
remains missing or ambiguous.

Conversation IDs are resolved only when exactly one imported conversation has that
provider ID. Mapping-format message references are resolved by the export's mapping node
ID, which remains unique even when provider message IDs repeat. Flat-format message IDs
are normalized using the same duplicate-suffix rule as the importer. Library-origin
message IDs are checked against the original raw export IDs, so repeated IDs remain
ambiguous rather than being assigned to whichever imported row happens to match.

Duplicate basenames, duplicate IDs, missing files, missing conversations, and missing
messages are preserved with explicit status values. The resolver does not guess.

## Run it

First import the archive and run the attachment catalog. Then:

~~~powershell
$env:MOSAIC_DATA_DIR = "D:\MOSAIC\data"

.\.venv\Scripts\mosaic-link-chatgpt-attachments.exe "YOUR-SOURCE-ARTIFACT-ID" --confirm-linking
~~~

The source ZIP is SHA-256 verified and safety-preflighted before scanning. The resolver
reads conversation JSON pointer metadata only; it does not extract, copy, preview, index,
OCR, transcribe, or execute attachment payloads.

## Stored data

The attachment_references table stores a stable reference key, reference type, asset and
metadata links where available, imported conversation/message links where available,
raw source identifiers, archive entry, field path evidence, separate asset/message
resolution statuses, and resolver version.

All reference updates for one source are committed in one SQLite transaction. Re-running
the same resolver version is idempotent; a later resolver version replaces older derived
reference rows for that source atomically.

## Remaining work

This slice establishes provenance links. The next separate command can extract
bounded document text from supported formats; see [ChatGPT attachment text extraction](chatgpt-attachment-extraction.md).
It does not build search indexes, preview files, transcribe audio, inspect images, or
deduplicate binary payload storage across different source archives.
