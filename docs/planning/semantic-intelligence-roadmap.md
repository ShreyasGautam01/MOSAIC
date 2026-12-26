# Semantic intelligence implementation roadmap

**Objective:** Build one evolving, evidence-grounded semantic representation of permitted conversation interactions, then apply retrieval, synthesis, reasoning, interaction analysis, and validated adaptation to it.

This workstream extends existing MOS-030–MOS-065; it does not replace them.

| Work package | Dependencies | Scope | Exit evidence |
|---|---|---|---|
| SI-01 Contracts | Canonical schemas | Typed episode output and evidence validation | Reject invalid fields, locators, fabricated IDs, and unsupported quotations |
| SI-02 Episode analysis | SI-01, MOS-031/032 | Bounded semantic analysis over deterministic user-turn episodes | Annotated episodes yield source-grounded, schema-valid reports |
| SI-03 Persistence | SI-01/02, MOS-040 | Semantic runs, observations, evidence and candidates; migrations after schema mapping | Transactional idempotent writes and versioned re-analysis |
| SI-04 Attachment evidence | Existing extraction, SI-01 | Typed references to extracted text, asset, extraction and source | Exact extraction trace and independent derivation permission checks |
| SI-05 Archive jobs | SI-02/03, MOS-013 | Local checkpoints, retries, cancellation, progress and resume | Kill/restart tests produce no lost or duplicate output |
| SI-06 Cross-conversation synthesis | SI-03/05, MOS-041/043 | Duplicate, relationship, corroboration, qualification, contradiction and supersession candidates | Adjudicated benchmark and false-merge measurements |
| SI-07 Retrieval/reasoning | SI-06, MOS-042/051 | FTS, metadata, relation traversal, time/context; embeddings only if justified | Multi-conversation answers cite evidence and preserve conflicts |
| SI-08 Interaction intelligence | SI-03/06 | Question intent, formulation, visible reasoning, error attribution, development patterns | Evidence-backed insights; user/assistant attribution validated |
| SI-09 Adaptation | SI-07/08, MOS-060–065 | Baseline/knowledge/adapted evaluation and reversible procedure promotion | Reproducible holdout results and user-approved changes |

## Pipeline invariants

1. Source records remain authoritative and separate from derived semantic records.
2. \`allow_derive\` is required; \`allow_index\` and \`allow_attachment_index\` do not grant derivation.
3. Each run is bounded to an episode and versioned by input hash, parser/segmentation, prompt, schema, and model version where available.
4. Model output is untrusted; validation and authorization run in application code.
5. Persistence is transactional and idempotent.
6. Re-analysis creates new runs and does not overwrite reviewed versions.
7. User and assistant events remain attributed separately.
8. Similarity produces candidates, not automatic merges or truth.
9. Missing evidence and unsupported modalities remain explicit.
10. No implicit cloud inference, scraping, hidden-CoT extraction, arbitrary code execution, or self-modification.

## Evaluation

Start with a small diverse pilot, then create a human-reviewed benchmark split by original source conversation. Include technical problem-solving, conceptual learning, research, debugging, planning, and everyday questions. Annotate attribution, objectives, constraints, claims/spans, decisions, corrections, outcomes, open questions, and interaction categories.

Measure reference validity, exact-span precision, extraction precision/recall, speaker attribution, explicit/inferred classification, objective/constraint retention, contradiction quality, false merges, synthesis coverage, unsupported inference, error attribution, retrieval relevance, citation coverage, runtime, memory, storage, and resume correctness.

Split by source conversation, not messages or episodes. Protect a holdout. Targets are not achieved metrics until measured with sample sizes and uncertainty.

## Delivered sequence — 2026-12-26

- **SI-01 complete:** strict Pydantic output contracts, typed evidence locators, source-message membership and exact-span checks, speaker-role validation, and candidate lifecycle protections.
- **SI-02 complete:** bounded prompts, local Ollama structured output, source/role validation, separate derivation and strategy gates, and a React episode preview.
- **SI-03 complete:** migration `0009_semantic_analysis.sql`, transactional versioned runs, stable episode membership, attributed observations, normalized evidence, candidate knowledge, and audit records.
- The persistence API requires an `Idempotency-Key`. Same-key/same-input retries return the existing run; reuse for a different input or strategy configuration conflicts.
- Storage, derivation, and strategy permissions are checked at the API boundary and rechecked inside the persistence transaction. The browser CORS policy permits the idempotency header.
- Knowledge and observations derived from model output remain candidates. The model cannot confirm its own output.
- **SI-04 complete:** bounded, redacted extracted attachment text is supplied only when a resolved asset/message relationship ties it to a message in the selected episode. The prompt records asset and extraction IDs, current extractor version, and linked message IDs.
- Attachment evidence requires an exact quotation and must resolve to the current extraction. Persistence rechecks extraction-link identity, text hash, extractor policy, and the complete episode-message linkage snapshot inside the transaction.
- Semantic derivation does not depend on attachment FTS permission. Indexing and derivation remain independent controls.
- Attachments not extracted, empty, unsupported, stale, ambiguous, unresolved, or outside the episode are excluded. No binary attachment payload is passed to the model.
- **SI-05 implemented:** a foreground CLI processes a stable source manifest one episode at a time, using the existing SQLite `processing_jobs` table for progress, retry state, cancellation, and resume.
- Each episode has a deterministic job-scoped idempotency key. Semantic persistence completes before the job cursor advances; a crash between those operations replays the existing run without duplicate model inference or writes.
- The worker claims a time-bounded lease to avoid concurrent processing. It checkpoints only at episode boundaries and rechecks source permissions before each episode.
- Bounded invocations can use `--max-episodes`; Ctrl+C marks the job cancelled and preserves the last durable cursor.
- Runbook: `docs/development/semantic-archive-analysis.md`.

## Next sequence

1. Run a small, human-reviewed pilot across technical problem-solving, conceptual learning, research, debugging, planning, and everyday conversations.
2. Create source-conversation-level train/holdout splits and annotate attribution, objectives, constraints, claims/spans, decisions, corrections, outcomes, and open questions.
3. Measure evidence validity, exact-span precision, attribution, explicit/inferred classification, unsupported inference, false merges, runtime, memory, storage, and failure recovery.
4. Use pilot errors to prioritize semantic topic segmentation and attachment-derived knowledge evidence.
5. Expand the bounded CLI pilot gradually after measured extraction quality is acceptable; do not enable archive-wide synthesis before source-level evaluation.

Cross-conversation synthesis, semantic retrieval/reasoning, and adaptive evaluation remain dependent work packages. Do not interpret roadmap targets as achieved metrics.
