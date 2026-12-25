# ChatGPT attachment text extraction

This slice stores bounded, source-grounded text from a small allowlist of attachment
formats. It reads each payload directly from the retained source ZIP; it never unpacks
the outer archive or writes attachment binaries to a separate directory.

## Supported formats

- Plain text: TXT, Markdown, CSV, JSON, TOML, XML, YAML and LOG. These are decoded
  and stored as raw text; JSON/TOML/YAML are not executed or interpreted.
- DOCX: reads only word/document.xml from the embedded document container, with
  limits on entry count, uncompressed size and XML size. DTD/entity declarations
  are rejected. Images and embedded files are not extracted.
- PDF: extracts the text layer with pypdf and fontTools support for embedded CFF Type1
  font encodings. It does not perform OCR, render pages, extract embedded files, or
  execute PDF actions. Install the optional attachments extra.

Archives (including nested ZIP), images, audio, video, Parquet, and other file types
remain catalogued but are not opened by this extractor.

## Install and run

From the latest resumable-import branch in the MOSAIC checkout:

~~~powershell
Set-Location D:\MOSAIC
git fetch origin
git switch feature/mos-002-resumable-chatgpt-import
git pull --ff-only origin feature/mos-002-resumable-chatgpt-import

$env:MOSAIC_DATA_DIR = "D:\MOSAIC\data"

.\.venv\Scripts\python.exe -m pip install -e ".[dev,attachments]"

.\.venv\Scripts\mosaic-catalog-chatgpt-attachments.exe "16e1bc0f-19de-4267-9eb7-aa10508d14e8" --confirm-catalog

.\.venv\Scripts\mosaic-link-chatgpt-attachments.exe "16e1bc0f-19de-4267-9eb7-aa10508d14e8" --confirm-linking

.\.venv\Scripts\mosaic-extract-chatgpt-attachments.exe "16e1bc0f-19de-4267-9eb7-aa10508d14e8" --confirm-extraction
~~~

The attachments extra installs pypdf and fontTools. fontTools is used by pypdf to
recover character mappings from embedded CFF Type1 fonts; without it, pypdf can warn
that some font encodings are not fully parsed and PDF text may contain missing or
incorrect characters. The extractor version is 0.1.1 so rerunning after this dependency
change creates an updated extraction result instead of silently reusing text extracted
without fontTools. The prior version's records are retained as history.

## Resource and storage limits

Defaults:

- Maximum one attachment payload read: 32 MiB.
- Maximum total payload bytes read per run: 512 MiB.
- Maximum extracted text stored per asset: 120,000 characters.
- Maximum PDF pages per asset: 300.
- DOCX inner container: at most 1,000 entries and 100 MiB declared uncompressed size;
  word/document.xml is limited to 16 MiB.

Hard limits are 128 MiB per asset, 2 GiB total, 120,000 text characters and 1,000
PDF pages. Command-line flags can lower or raise defaults within those hard bounds.
Files exceeding a limit are recorded with a status; the process does not expand the
limit automatically.

## Persistence, deduplication and reruns

Extracted text is stored in attachment_extractions, separately from binary payloads.
The attachment_asset_extractions table links a physical archive asset to the shared
extraction result. Identical SHA-256 content with the same effective extension and
extractor policy shares one extraction record, while each source asset keeps its own
link. The extractor policy (size, total-byte, text and PDF-page limits) is part of the
version identity, so a changed policy does not silently reuse a result created under
different limits.

Each asset result is committed in its own SQLite transaction. If a run is interrupted,
rerunning the same command with the same limits skips assets already completed for
that policy. Storage permission is checked before starting and again before each write.
Local extraction requires --confirm-extraction.

## Status meanings

- extracted / truncated / empty: text extraction completed with the stated outcome.
- unsupported_type: format is outside the allowlist (including nested archives).
- ambiguous_type: filename and library metadata disagree about file type.
- too_large / too_many_pages: a resource limit prevented extraction.
- encrypted / unsupported_encoding / parser_unavailable: required input or parser
  capability is unavailable without attempting unsafe work.
- corrupt / failed: the file or parser could not be safely processed.

## Explicit non-goals

This command does not create FTS entries, embeddings, semantic summaries, OCR or
transcripts. It does not preview media or extract nested archives. Optional attachment
search is a separate provider-permission-gated step; see
[ChatGPT attachment search](chatgpt-attachment-search.md). Semantic derivation remains
a separate permission-gated operation.
