# Resumable local ChatGPT archive import

The mosaic-import-chatgpt command imports a ChatGPT export ZIP in bounded JSON-file
batches. It complements the read-only mosaic-preflight command.

## Storage location

The importer retains a managed copy of the original ZIP in MOSAIC's content-addressed
source store. Ensure the MOSAIC data directory is on a drive with enough free space for
the archive copy plus the SQLite database and indexes.

For example, in PowerShell, before starting the import:

~~~powershell
$env:MOSAIC_DATA_DIR = "D:\MOSAIC\data"
~~~

This setting applies to the current PowerShell session. The archive itself is not modified.

## Run the import

~~~powershell
.\.venv\Scripts\mosaic-import-chatgpt.exe "D:\path\to\chatgpt-export.zip" --confirm-local-storage
~~~

Local indexing and semantic derivation are disabled by default. Add --allow-indexing
to index message text in SQLite FTS. Add --allow-semantic-analysis only when you are
ready to permit later source-grounded extraction. Strategy analysis additionally requires
--allow-strategy-analysis; cross-provider transfer is a separate opt-in.

## Resume after interruption

Run the exact same command again. MOSAIC identifies the source by SHA-256 and resumes
from the next conversation JSON batch whose database transaction has not committed.
A completed, clean archive is detected as a duplicate and is not imported again.

A completed **partial** import is different: after a parser upgrade, rerunning the same
command starts one repair pass from the beginning of the archive. Existing conversation
records are skipped idempotently, while records that the newer parser can now understand
are inserted. The source is marked complete only when the repair pass finishes without
parser warnings. Repeating the command with the same parser version does not repeatedly
reprocess an unresolved partial archive.

Each batch persists its conversation/message rows and advances the processing-job cursor
inside one SQLite transaction. A crash therefore cannot commit a batch without also
committing its resume checkpoint.

## Current scope

- Imports conversations.json and numbered conversations-NNN.json files together.
- Preserves repeated provider message IDs as distinct message records.
- Resolves message parent relationships using exported mapping node IDs when available.
- Retains the original ZIP as one source artifact.
- Preserves conversation shells that have metadata but no parseable message nodes.
- Can repair completed partial imports after a parser-version upgrade without duplicating
  previously stored conversations.
- Reports progress after each committed conversation JSON file.
- Uses the existing processing_jobs table for durable progress and retry state.

Attachments remain preserved in the retained original ZIP during conversation import.
After import, the separate [ChatGPT attachment inventory](chatgpt-attachment-catalog.md)
command can catalogue .dat entries and library metadata. Attachment-to-message links and
document text extraction remain subsequent work. Neither command unpacks nested ZIP
attachments or executes imported code.

## Preflight and acceptance

Run mosaic-preflight before importing an unfamiliar export. Warnings such as unmapped
assets or repeated message IDs are visible in the preflight report; they do not by
themselves imply that a conversation record should be discarded.

The first local acceptance run should compare imported conversation and message counts
with the preflight counts, then verify representative branched conversations after
restarting MOSAIC.
