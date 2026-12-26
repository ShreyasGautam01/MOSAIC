# ADR-003: Unified, source-grounded semantic intelligence model

- **Status:** Accepted for incremental implementation
- **Date:** 2026-12-26
- **Scope:** Semantic representation and analysis boundaries; no database engine change.

## Context

Mosaic already imports canonical conversations, preserves provenance, supports full-text search, stores candidate knowledge, and has initial manual/local analysis paths. It does not yet have a coherent representation of interaction events, speaker-attributed assertions, reasoning observations, decisions, evidence, and cross-conversation relationships.

Independent summaries or profile stores would duplicate information and make attribution, contradiction handling, and historical evolution difficult. Sending the entire archive to one model would be unbounded, difficult to validate, and resource-intensive.

## Decision

1. Maintain one shared semantic model above the canonical source layer.
2. Keep source artifacts and messages authoritative. Derived records reference source IDs and do not replace source content.
3. Distinguish interaction events, speaker-attributed assertions, reasoning observations, knowledge items, decisions, procedures, outcomes, and relationships. An assertion records what a speaker said; it does not establish truth.
4. Reuse existing SQLite knowledge and relationship structures where semantics fit. Add migrations only after mapping persisted concepts to existing entities and constraints.
5. Use versioned Pydantic model-output contracts. Generate derived IDs server-side and validate message references and exact spans before persistence. Validate attachment and experiment locators against database records.
6. Keep model output candidate until reviewed or supported by approved evaluation. Models cannot self-confirm, self-promote, or change policy.
7. Analyse one bounded episode at a time, then consolidate through evidence-backed cross-conversation candidates.
8. Keep the modular monolith, FastAPI, SQLite/FTS5, and optional loopback-only Ollama runtime. Do not add a graph database, vector database, cloud service, fine-tuning, or agent runtime without measured need and a separate ADR.
9. Treat user-interaction understanding as derived views over attributed interactions and outcomes, not a language-only product or personality inference engine.

## Invariants

- Every semantic observation has source attribution and evidence.
- Every message reference belongs to the analysed episode/conversation.
- Exact message spans occur verbatim in cited messages.
- User and assistant events remain distinguishable.
- Conflicts, temporal changes, and superseded decisions remain inspectable.
- Derivation permission is checked separately from search-index permission.
- External transfer remains explicit and user-mediated.
- Validation failure commits no analysis records.

## Alternatives considered

- **One summary per conversation:** Rejected as canonical representation; summaries flatten attribution, assertions, evidence, decision states, and relationships.
- **Vector database as knowledge store:** Rejected; embeddings may assist candidate retrieval but do not replace provenance, typed relations, lifecycle, and conflict handling. SQLite remains canonical.
- **Separate profile database:** Rejected; user-interaction insights share source events and evidence with all other semantic capabilities.
- **One prompt for the whole archive:** Rejected; it is unbounded, non-resumable, difficult to reproduce, and weakly attributable.

## Consequences

The shared model supports retrieval, synthesis, interaction analysis, and user-development insights without duplicating source interpretation. Typed contracts and later migrations add implementation work. Semantic quality must be measured with annotated data. Cross-conversation synthesis remains a separate stage; it cannot be assumed from per-conversation summaries.

## Implementation boundary

SI-01 implements strict episode-analysis contracts and source-reference/span validation only. It does not claim the full semantic pipeline, persistence, archive-wide processing, or reasoning interface is operational.
