# Implementation status

This document distinguishes implemented behaviour from the product roadmap. It is not a claim that the product has passed release acceptance.

## Implemented in the current vertical slice

- Local FastAPI application factory; loopback-only settings validation and trusted-host/origin checks.
- SQLite database migration runner, foreign-key enforcement, WAL mode, FTS5 checks, and explicit schema migrations.
- ChatGPT export ZIP/JSON parsing for tested common mapping/flat shapes.
- Read-only ChatGPT archive preflight for legacy and numbered conversation JSON files, asset filename mappings, library metadata, export manifests, archive safety, and optional chunked SHA-256 duplicate detection.
- Resumable local ChatGPT archive import CLI that retains a managed content-addressed source ZIP and commits one numbered conversation JSON file per SQLite transaction.
- Import-job checkpoint and conversation/message writes are committed atomically, allowing the same command to resume after interruption without reinserting completed batches.
- Mapping-node-based parent resolution preserves branch links even when provider message IDs repeat.
- Empty ChatGPT conversation shells retain their source metadata; completed partial imports can be repaired after a parser-version upgrade without duplicating previously stored conversations.
- ChatGPT attachment inventory CLI catalogues physical .dat entries and export-provided library metadata, computes bounded streaming SHA-256 hashes, and records exact or ambiguous asset matches without extracting payloads.
- ChatGPT attachment relationship resolver records raw message attachment pointers and library-origin IDs as auditable references, resolving only unique conversation/message/asset matches and preserving ambiguous or missing outcomes.
- Bounded attachment text extraction for TXT/Markdown/CSV/JSON/TOML/XML/YAML/LOG, PDF text layers and DOCX main-document text; stores content-addressed extraction results separately from source ZIP bytes, enforces local-storage permission and resource limits, and does not index or derive knowledge.
- Optional attachment-text FTS5 indexing and workspace-scoped search endpoint, controlled by the existing provider-wide allow_index permission; revocation removes the attachment index and re-enabling rebuilds it.
- React UI provides separate message/attachment search modes and an explicit ChatGPT allow_index control in Settings, disclosing that indexing applies provider-wide.
- Attachment search results open a workspace-scoped provenance view showing physical asset identity, extracted text, library metadata and recovered message references; deleted-source records are excluded.
- Manual TXT/Markdown transcript import.
- ZIP safety validation with no filesystem extraction.
- Content-addressed original source storage and exact-file duplicate detection.
- Canonical conversations/messages with source IDs, parent links, sequence numbers, metadata and content hashes.
- Deterministic episode segmentation and message/knowledge FTS search.
- Provider-specific storage/indexing/derivation/strategy/transfer permissions; indexing is optional and the FTS index is removed/rebuilt when policy changes.
- User-recorded provider policy review attestations with HTTPS policy references; cross-provider transfers require both source and destination policy records to be marked `allowed_with_conditions`.
- Permission-aware search-index removal/rebuild. For a knowledge item with multiple provider-backed sources, indexing requires every such source to permit indexing.
- Analysis prompts that ask for observable behaviour only, not hidden chain-of-thought; credential-like string redaction before outbound analysis.
- Optional local Ollama structured-output adapter restricted to loopback.
- Candidate knowledge with message-level provenance and exact-quote verification.
- Explicit user confirm/reject/withdraw review, versioning, feedback and audit records.
- Candidate/rejected/withdrawn knowledge is blocked from context packets; only user-confirmed or validated states are exportable.
- Objective/context packet APIs and server-issued, 24-hour single-use analysis handoffs bound to workspace, source conversation, source provider, destination provider, content hash, and redaction report. Provider attribution is derived from the handoff record, not a client field. Permissions and policy status are rechecked transactionally when returned analysis is persisted.
- Objective response provider attribution is derived from the prepared context packet, not a client field; destination and source-transfer policies are rechecked before response persistence, and each session accepts one response.
- React UI for Overview, Import, Conversations, Knowledge review, message/attachment search, and ChatGPT full-text indexing permissions.

## Semantic intelligence workstream (SI)

### Implemented in the current semantic feature branch
- SI-01 strict Pydantic contracts for episode analysis: attributed interaction events, assertions, visible reasoning observations, decisions, knowledge candidates, open questions, and typed evidence locators.
- Server-side validation rejects message IDs outside the episode, exact quotations absent from their cited messages, mismatched speaker roles, malformed attachment/experiment locators, and model attempts to mark knowledge as user-confirmed.
- SI-02 bounded single-episode prompt construction with canonical-order checks, 80-message / 40,000-character episode limits, a 12,000-character per-message limit, credential-like redaction, and no silent truncation.
- Optional Ollama structured-output support for the episode-analysis schema, restricted to loopback.
- Local API and React workspace preview for one selected deterministic episode. The preview is schema- and source-validated but **not persisted**; no new semantic database migration is included yet.

### Remaining limitations
- Episode boundaries still use the existing deterministic user-turn heuristic. The preview does not claim semantic segmentation or prove that every resulting slice is a coherent topic.
- Semantic analysis of attachment text is not yet implemented.
- Preview results, semantic run metadata, interaction observations, and speaker-attributed assertions are not persisted.
- Cross-conversation consolidation, relationship discovery, archive-wide jobs, and multi-hop reasoning remain unimplemented.
- The older whole-conversation local-analysis action remains available as a separate existing path.

## Not implemented yet

- Claude and Gemini export adapters. These require real, redacted, versioned fixtures before claims of support.
- Browser-based large-file upload, API job polling, background worker lifecycle, and import-progress UI; the current resumable import path is a local CLI.
- Standalone attachment blob storage and physical payload extraction; current attachment bytes remain inside the retained source ZIP.
- Semantic processing of extracted attachment text, embeddings and knowledge candidate generation; current attachment search is lexical FTS5 only.
- Dependency-aware source deletion and full data-retention UI.
- Semantic embeddings, vector retrieval, knowledge graph relationship suggestions, and cross-conversation consolidation.
- Fully persisted/versioned episode analysis, semantic segmentation beyond the user-turn heuristic, disagreement resolution, strategy comparison, and model performance ledger.
- Objectives and parallel/sequential/adversarial coordination UI.
- Experiment design/runner, benchmark suite management, and evidence-gated procedure promotion.
- Browser companion. No provider page scraping, DOM access, cookies, auto-fill, or auto-submit is included.
- Encrypted backup/export, Windows installer, and end-user recovery workflow.

## Validation performed
- GitHub Actions run [50674861943](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/50674861943): attachment full-text search backend passed **72 tests** on Python 3.11, 3.12 and 3.13; Ruff, compilation, frontend typecheck and build passed.

- Local backend pytest suite: **34 passed**.
- Local Python bytecode compilation: passed.
- GitHub Actions run [41818979251](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/41818979251): Ruff, bytecode compilation, and all 34 backend tests passed on Python 3.11, 3.12, and 3.13.
- The same CI run successfully installed frontend dependencies, passed the TypeScript typecheck, and produced a Vite production build.
- The preparation environment cannot resolve `registry.npmjs.org`, so a frontend `package-lock.json` has not yet been generated. CI success verifies the current install/build, but the transitive dependency graph is not yet pinned for reproducible local installs.
- GitHub Actions run [50669302436](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/50669302436) for the resumable archive-import slice: 46 tests passed on Python 3.11; Python 3.12/3.13 backend jobs and frontend typecheck/build passed.
