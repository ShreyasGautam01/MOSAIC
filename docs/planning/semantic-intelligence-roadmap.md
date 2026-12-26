# Semantic intelligence implementation roadmap

**Objective:** Build one evolving, evidence-grounded semantic representation of permitted conversation interactions, then apply retrieval, synthesis, reasoning, interaction analysis, and validated adaptation to it.

This workstream extends existing MOS-030–MOS-065; it does not replace them.

| Work package | Dependencies | Scope | Exit evidence |
|---|---|---|---|
| SI-01 Contracts | Canonical schemas | Typed episode output and evidence validation | Reject invalid fields, locators, fabricated IDs, and unsupported quotations |
| SI-02 Episode analysis | SI-01, MOS-031/032 | Better semantic segmentation and staged bounded analysis | Annotated conversations yield complete, source-grounded reports |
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

## Immediate sequence

1. SI-01 contracts and tests.
2. Semantic model and ADR-003.
3. SI-02 episode analysis without a DB migration until persistence mapping is reviewed.
4. SI-03 persistence and migration tests.
5. Pilot on diverse conversations before archive-wide processing.


## Implementation update — 2026-12-26

- **SI-01 implemented:** strict Pydantic output contracts, typed evidence locators, source-message membership and exact-span checks, speaker-role checks, and self-confirmation rejection. No database migration was needed for this contract-only slice.
- **SI-02 implemented as a preview vertical slice:** bounded prompt generation, local Ollama structured output, source/role validation, derivation/strategy permission checks, API endpoint, and React preview UI.
- **Not yet complete:** semantic episode boundary discovery, persistent/versioned semantic runs and observations, attachment-text semantic analysis, resumable whole-archive orchestration, and cross-conversation synthesis. The current preview deliberately does not persist its output.


## Implementation update — SI-03

Semantic results can now be committed transactionally as:
- a versioned `semantic_runs` row with input/output hashes, schema/prompt/segmentation versions, model label, redaction report, and validation report;
- a stable episode row and `episode_messages` membership;
- speaker-attributed `semantic_observations` for interactions, assertions, reasoning and decisions;
- normalized `semantic_observation_evidence` rows;
- candidate `knowledge_items` and source-linked `knowledge_evidence`.

The persistence endpoint requires an `Idempotency-Key`. It reuses an existing run for the same key/input and rejects reuse for a different input. The transaction rechecks source derivation and strategy permissions. Model-generated records remain candidates.

Still pending: semantic topic segmentation, attachment text in the analysis prompt, full archive jobs, cross-conversation synthesis, semantic retrieval/reasoning, and user-interaction intelligence views.
