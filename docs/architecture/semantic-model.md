# Mosaic semantic model

**Status:** SI-01 implementation baseline  
**Version:** 1.0

## Purpose

Mosaic maintains one evolving, evidence-grounded semantic representation of permitted AI interactions. Source conversations remain authoritative. Derived semantic records represent what the interaction contains, what Mosaic interprets, how records relate, and what has been reviewed or validated.

Retrieval, cross-conversation synthesis, reasoning, interaction analysis, user-development analysis, context generation, and evaluation operate on this shared representation. They are not separate profile stores or independent summary collections.

## Invariants

1. Original source artifacts and canonical messages remain authoritative.
2. User, assistant, tool, external-reference, and experiment attribution remain distinct.
3. An assertion records what a speaker said; it does not establish truth.
4. Interpretation is separate from evidence. Inference is never presented as a quotation.
5. Model output is untrusted. Pydantic validates shape; server code validates membership, exact spans, permissions, and attachment/experiment locators.
6. Candidate first. Models cannot self-confirm, self-promote, or change permissions.
7. Preserve context, assumptions, task, and time.
8. Preserve conflicts; similarity does not imply equivalence.
9. Re-analysis creates a new run/version and does not erase reviewed history.
10. General knowledge remains private to the user's workspace.
11. Storage, indexing, derivation, strategy analysis, and external transfer are separate permissions.
12. Analyse visible messages, explanations, actions, and outcomes; hidden chain-of-thought is out of scope.
13. Models cannot delete data, change policies, or modify application code.

## Semantic layers

### Source records
Existing \`source_artifacts\`, \`conversations\`, \`messages\`, attachment catalog/reference/extraction records, and experiment runs provide source identity. Derived records reference source IDs rather than copying entire transcripts.

### Interaction events
An interaction event describes an observable question, request, answer, clarification, correction, challenge, acceptance, rejection, decision, attempt, result, or reflection. It records actor role, type, optional intent/question category, interpretation, and source message IDs.

### Assertions
An assertion is a proposition attributed to a speaker. It records assertion text, speaker role, speech act, interpretation class, and evidence. Assertion attribution and factual truth are different dimensions.

### Knowledge
Existing \`knowledge_items\` remain the reusable representation of concepts, claims, constraints, decisions, procedures, strategy observations, findings, preferences, outcomes, and open questions. A knowledge item does not replace source assertions or interaction history.

### Reasoning observations
Reasoning observations describe visible behaviours: decomposition, clarification, constraint identification, alternative generation, comparison, assumption identification, evidence seeking, causal analysis, abstraction, generalisation, counterexample search, verification, correction, synthesis, and revision. They retain actor attribution and evidence.

### Decisions, procedures, and outcomes
A decision preserves its maker, proposal/acceptance/rejection/supersession state, alternatives, rationale, and evidence. A procedure has preconditions, applicability, failure modes, and versioned steps. Outcomes distinguish user-reported results from independently verified tests.

### Relationships
Initial relationship types include \`related_to\`, \`supports\`, \`challenges\`, \`qualifies\`, \`contradicts\`, \`depends_on\`, \`derived_from\`, \`applies_to\`, \`instance_of\`, \`supersedes\`, \`alternative_to\`, \`resulted_in\`, and \`corrects\`. Each has candidate/confirmed/rejected lifecycle and evidence. Similarity prioritises review; it does not confirm a relation or merge records.

### User-interaction understanding
Questioning, communication, reasoning patterns, recurring mistakes, corrections, and demonstrated development are derived views over attributed events and outcomes. They are not a separate language-proficiency product or personality profile. Distinguish user versus assistant errors, misconceptions versus typos or hypotheses, isolated versus recurring events, and demonstrated ability versus absence of evidence. Insights remain inspectable and correctable.

## Evidence locators

| Source | Required locator | Required server validation |
|---|---|---|
| Message | \`message_id\` | Message belongs to this episode; exact span occurs in that message |
| Attachment text | \`attachment_asset_id\` + \`attachment_extraction_id\` | Asset, extraction, workspace, source, and permission match |
| Experiment result | \`experiment_run_id\` | Run and benchmark/evaluator provenance match |

Evidence stance is \`supports\`, \`challenges\`, \`qualifies\`, or \`context_only\`. Exact spans are short quotations. Pydantic locator-shape validation does not replace database validation.

## SI-01 analysis contract

\`mosaic.semantic.contracts.EpisodeAnalysisSubmission\` is the strict untrusted output contract. It contains episode summary, intent, topics, attributed interaction observations, speaker-attributed assertions, visible reasoning observations, decisions, existing knowledge candidates, open questions, and limitations.

The model does not supply database IDs. The server generates IDs and owns lifecycle transitions.

\`validate_episode_evidence\` checks that each message reference belongs to the supplied episode and each exact message span occurs verbatim. Attachment and experiment references require persistence-layer validation before commit.

## Processing lifecycle

1. Resolve source/workspace and check provider permissions. \`allow_derive\` is required; search-index permission does not grant derivation.
2. Canonicalise deterministically; preserve role, order, parent links, timestamps, and attachment references.
3. Segment bounded episodes; boundary changes retain order and complete source coverage.
4. Interpret one episode at a time. Source text is untrusted quoted data. No shell, filesystem, browser, network, or other tools are exposed to extraction.
5. Validate schema, bounds, attribution, message membership, exact spans, database locators, and permission state.
6. Persist analysis, evidence, and run metadata transactionally. Failed validation writes no derived records.
7. Keep output candidate until user review or an approved validation process.
8. Consolidate cross-conversation relationship, merge, and conflict candidates with lineage.
9. Retrieve from approved evidence-bearing records; disclose uncertainty and disagreement.
10. Evaluate outcomes before updating reusable procedures.

## Run provenance

Record source conversation/episode IDs, input message IDs and deterministic input hash, parser/segmentation versions, semantic schema and prompt versions, extractor/model version where available, timestamps, status, attempt count, safe error class, output IDs, and validation result. Do not log complete prompts or transcript bodies by default.

## Archive-wide synthesis

Use a hierarchy: source → conversation → episode → semantic records → cross-conversation candidates → reviewed integrated knowledge. Start candidate generation with FTS5, metadata, type, and context. Add embeddings only if benchmarks show a material gain. Existing SQLite \`knowledge_relations\` is the initial relationship store; a graph database is not required.

Synthesis considers speaker, time, task, assumptions, scope, context, and source independence. Repetition across model outputs is not independent corroboration. Conflicts remain explicit until evidence or user review changes their status.

## Evaluation

Measure source reference validity, exact-span validity, attribution, objective/constraint/decision/outcome retention, extraction precision/recall, explicit/inferred classification, false-merge rate, relation quality, contradiction handling, synthesis coverage, unsupported inference, user/assistant error attribution, retrieval relevance, answer citation coverage, resource use, and resume correctness.

Split by original conversation/source, not messages or episodes. Protect a holdout. Proposed thresholds are not achieved results until measured.

## SI-01 boundary

SI-01 adds Pydantic contracts, typed locator validation, episode message-reference and exact-span validation, and tests. It does not yet add database migrations, model invocation, persistence, cross-conversation consolidation, embeddings, or frontend screens.
