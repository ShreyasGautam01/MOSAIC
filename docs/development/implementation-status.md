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

### Implemented
- SI-01 semantic contracts, typed evidence locators, source membership and exact-span checks, role attribution validation, and candidate lifecycle protections.
- SI-02 bounded episode prompt, local Ollama structured output, permission gates, and a source-validated preview UI.
- SI-03 migration `0009_semantic_analysis.sql` adds semantic runs, attributed semantic observations and normalized evidence links; links candidate `knowledge_items` to the run.
- SI-03 local analysis endpoint can persist a validated episode result transactionally. It stores interaction events, speaker-attributed assertions, reasoning observations, decisions, and knowledge/open-question candidates.
- SI-03 uses a required `Idempotency-Key` to prevent duplicate semantic runs on retries. The same key cannot be reused for a different episode input.
- User-facing knowledge items remain `candidate`; observations remain `candidate`. No model output can self-confirm.
- SI-04 supplies bounded, redacted extracted attachment text to episode analysis only when resolved relationship records link it to a selected episode message. Attachment evidence uses asset/extraction IDs and exact quotations.
- The current extractor version, extraction-link identity, extracted-text hash, and full episode-message relationship set are rechecked inside the persistence transaction. Attachment FTS permission is not required for semantic derivation.

- SI-05 adds the foreground `mosaic-analyse-chatgpt` CLI. It reuses SQLite `processing_jobs`, snapshots the source conversation manifest, and checkpoints each episode after its semantic run is durable.
- The job uses deterministic per-episode idempotency keys. A crash after persistence but before checkpoint replays the existing run and does not duplicate model inference or semantic records.
- It supports bounded batches (`--max-episodes`), Ctrl+C cancellation, retries from the last committed episode, and a stale-worker lease. It requires an explicit confirmation flag, source storage/derivation permissions, and a configured loopback Ollama model.

### Remaining limitations
- Segmentation still uses the deterministic user-turn boundary heuristic; semantic topic segmentation is not implemented.
- Attachment text can now support semantic observations and assertions. Creating knowledge candidates whose primary provenance is attachment text, semantic topic segmentation, and attachment-derived retrieval remain future work.
- Archive-wide resumable jobs, cross-conversation synthesis, semantic retrieval/reasoning and adaptive evaluation remain unimplemented.
- The existing whole-conversation analysis flow remains separate.

## Semantic evaluation workstream (EV)

### Implemented
- EV-01 defines the human-reviewed semantic evaluation pilot, source-grounding invariants, privacy boundaries, dataset splits, annotation protocol, metrics, provisional gates, and EV-01–EV-06 delivery sequence in `docs/development/semantic-evaluation.md`.
- EV-02 adds strict Pydantic contracts for reference evidence, reference records, episode annotations, and versioned evaluation datasets.
- Dataset validation enforces unique IDs, timezone-aware creation metadata, source-fingerprint consistency, conversation-level split isolation, and adjudicated holdout cases with at least two distinct reviewers.
- Each case stores its exact episode message-ID membership. Evidence validation requires the supplied message mapping to match that set, checks exact source spans, and verifies attachment extraction identity and linkage to a message in that episode.
- Local manifest loading is offline and read-only. Reads are bounded to 10 MiB, duplicate JSON object keys are rejected, and validation errors do not echo source payloads or local file paths.
- Public test data is synthetic. Real transcripts and private annotations remain under the ignored local `data/evaluation/semantic/` directory.

### Implemented (EV-03)
- EV-03 normalizes saved episode-analysis output into stable, typed prediction records and preserves semantic run, source, model, prompt, segmentation, schema and output-hash metadata.
- Semantic equivalence requires an explicit, complete two-reviewer adjudication. Links are one-to-one and cannot cross record types; unmatched references and predictions become false negatives and false positives.
- The deterministic evaluator calculates per-record-type and aggregate precision/recall/F1, macro-F1, speaker attribution accuracy, explicit/inferred accuracy, dimension-label accuracy, evidence-locator precision/recall, source resolvability and exact-span validity.
- Development and holdout cases are evaluated in separate reports. Experiment-result citations remain explicitly unverifiable until a workspace-scoped experiment evidence resolver exists.
- The evaluator is pure in-memory computation over supplied source text and saved outputs. It does not invoke models, access the filesystem or mutate knowledge.

### Implemented (EV-04)
- EV-04 adds a read-only adapter that loads an explicitly selected saved semantic run for each annotated case. It never guesses the latest run, creates a processing job, calls Ollama, or writes an evaluation result to SQLite.
- The adapter checks workspace/conversation ownership, current storage and derivation permissions, source retention and parse status, source archive fingerprint, completed run status, exact persisted episode membership, and stored output SHA-256.
- It rejects unsupported prompt or segmentation versions and revalidates the current canonical message/attachment inputs against the semantic run's original input hash. It also rechecks current strategy-analysis permission and message attribution/evidence.
- Integration tests verify that evaluation leaves semantic runs, observations, evidence, knowledge, audit events and processing jobs unchanged. They also test rejection of changed source hashes, revoked permissions and modified canonical message content.

### Remaining limitations
- No `mosaic-eval-semantic` CLI or persistent evaluation-report storage exists yet. The current API is a Python service/function interface and returns an in-memory scorecard.
- No real-conversation pilot has been annotated or evaluated. Provisional targets in the evaluation plan are not measured results.
- Experiment-result evidence is reported as unverifiable until a dedicated resolver is implemented.
- The evaluator does not invoke Ollama and does not modify operational semantic records or knowledge.

## Not implemented yet

- Claude and Gemini export adapters. These require real, redacted, versioned fixtures before claims of support.
- Browser-based large-file upload, API job polling, background worker lifecycle, and import-progress UI; the current resumable import path is a local CLI.
- Standalone attachment blob storage and physical payload extraction; current attachment bytes remain inside the retained source ZIP.
- Attachment-derived knowledge candidates, embeddings and semantic retrieval; current attachment search remains lexical FTS5 only.
- Dependency-aware source deletion and full data-retention UI.
- Semantic embeddings, vector retrieval, knowledge graph relationship suggestions, and cross-conversation consolidation.
- Semantic segmentation beyond the user-turn heuristic, disagreement resolution, strategy comparison, and model performance ledger.
- Objectives and parallel/sequential/adversarial coordination UI.
- Experiment design/runner, benchmark suite management, and evidence-gated procedure promotion.
- Browser companion. No provider page scraping, DOM access, cookies, auto-fill, or auto-submit is included.
- Encrypted backup/export, Windows installer, and end-user recovery workflow.

## Validation performed

- GitHub Actions run [51995384007](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51995384007) for EV-01–04: **188 backend tests passed on each of Python 3.11, 3.12, and 3.13**; focused mypy over 10 semantic-evaluation source/test files, Ruff, bytecode compilation, frontend TypeScript typecheck and Vite production build passed. One non-blocking Starlette/httpx TestClient deprecation warning remains.
- GitHub Actions run [51994363030](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51994363030) for EV-03: **184 backend tests passed on each of Python 3.11, 3.12, and 3.13**, focused mypy, Ruff, bytecode compilation and frontend typecheck/build passed.
- GitHub Actions run [51968566910](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51968566910) for EV-01–02: **165 backend tests passed on each of Python 3.11, 3.12, and 3.13**, focused mypy, Ruff, bytecode compilation and frontend typecheck/build passed.

- GitHub Actions run [51963643807](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51963643807) for SI-04: Ruff, Python bytecode compilation, **130 backend tests passed on each of Python 3.11, 3.12, and 3.13**, frontend TypeScript typecheck, and Vite production build all passed.
- GitHub Actions run [51964739931](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51964739931) for SI-05: Ruff, Python bytecode compilation, **137 backend tests passed on each of Python 3.11, 3.12, and 3.13**, frontend TypeScript typecheck, and Vite production build all passed.
- Earlier CI runs reported one non-blocking Starlette/httpx TestClient deprecation warning.
- GitHub Actions run [50674861943](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/50674861943): attachment full-text search backend passed **72 tests** on Python 3.11, 3.12 and 3.13; Ruff, compilation, frontend typecheck and build passed.

- Local backend pytest suite: **34 passed**.
- Local Python bytecode compilation: passed.
- GitHub Actions run [41818979251](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/41818979251): Ruff, bytecode compilation, and all 34 backend tests passed on Python 3.11, 3.12, and 3.13.
- The same CI run successfully installed frontend dependencies, passed the TypeScript typecheck, and produced a Vite production build.
- The preparation environment cannot resolve `registry.npmjs.org`, so a frontend `package-lock.json` has not yet been generated. CI success verifies the current install/build, but the transitive dependency graph is not yet pinned for reproducible local installs.
- GitHub Actions run [50669302436](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/50669302436) for the resumable archive-import slice: 46 tests passed on Python 3.11; Python 3.12/3.13 backend jobs and frontend typecheck/build passed.
- GitHub Actions run [51968394778](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51968394778) for EV-01–02: **165 backend tests passed on each of Python 3.11, 3.12, and 3.13**; focused mypy check, Ruff, bytecode compilation, frontend TypeScript typecheck, and Vite production build passed. One non-blocking Starlette/httpx TestClient deprecation warning remains.

- GitHub Actions run [51963643807](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51963643807) for SI-04: Ruff, Python bytecode compilation, **130 backend tests passed on each of Python 3.11, 3.12, and 3.13**, frontend TypeScript typecheck, and Vite production build all passed.
- GitHub Actions run [51964739931](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51964739931) for SI-05: Ruff, Python bytecode compilation, **137 backend tests passed on each of Python 3.11, 3.12, and 3.13**, frontend TypeScript typecheck, and Vite production build all passed.
- Both CI runs reported one non-blocking Starlette/httpx TestClient deprecation warning.
- GitHub Actions run [50674861943](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/50674861943): attachment full-text search backend passed **72 tests** on Python 3.11, 3.12 and 3.13; Ruff, compilation, frontend typecheck and build passed.

- Local backend pytest suite: **34 passed**.
- Local Python bytecode compilation: passed.
- GitHub Actions run [41818979251](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/41818979251): Ruff, bytecode compilation, and all 34 backend tests passed on Python 3.11, 3.12, and 3.13.
- The same CI run successfully installed frontend dependencies, passed the TypeScript typecheck, and produced a Vite production build.
- The preparation environment cannot resolve `registry.npmjs.org`, so a frontend `package-lock.json` has not yet been generated. CI success verifies the current install/build, but the transitive dependency graph is not yet pinned for reproducible local installs.
- GitHub Actions run [50669302436](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/50669302436) for the resumable archive-import slice: 46 tests passed on Python 3.11; Python 3.12/3.13 backend jobs and frontend typecheck/build passed.
