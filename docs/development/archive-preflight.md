# ChatGPT archive preflight

Mosaic's preflight command inspects a ChatGPT export ZIP without extracting entries,
importing conversations, or modifying the source archive.

## Run locally

Install the project in editable mode, then run:

~~~powershell
mosaic-preflight "D:\path\to\chatgpt-export.zip"
~~~

To identify exact duplicate .dat attachments, opt into streaming SHA-256 hashing:

~~~powershell
mosaic-preflight "D:\path\to\chatgpt-export.zip" --hash-assets
~~~

To write a detailed local JSON report:

~~~powershell
mosaic-preflight "D:\path\to\chatgpt-export.zip" --hash-assets --json-out ".\preflight-report.json"
~~~

The JSON report contains archive entry paths and original attachment filenames. Keep it
private and do not commit it to the repository.

## What is inspected

- Legacy conversations.json and numbered conversations-NNN.json files.
- Conversation and message counts, unique provider IDs, and duplicate IDs.
- conversation_asset_file_names.json and library_files.json.
- export_manifest.json and sites/export_manifest.json summary counts.
- .dat attachment inventory, original-name extensions, and mapped/unmapped counts.
- Library thread/message identifier matches and visible message asset pointers.
- ZIP paths, symbolic links, encryption flags, entry count, expanded sizes, and compression ratios.
- Optional exact duplicate detection by incrementally hashing attachment contents.

## Safety and scope

Preflight does not extract archive entries, execute files, recursively open nested ZIP
attachments, or persist any imported content. JSON metadata entries and each conversation
batch are inspected under explicit size and count limits. Asset hashing is opt-in and reads
attachments in fixed-size chunks under a total hashing budget.

A successful preflight is an inventory result, not an import approval. The later importer
must repeat security validation at the point of use and must provide transactional,
recoverable persistence.
