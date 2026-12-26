# Semantic evaluation pilot and harness

**Status:** EV-01–EV-04 implemented; EV-05 local pilot-preparation CLI implemented; human annotation pilot remains pending  
**Specification version:** 1.3  
**Scope:** Evaluation of source-grounded episode-level semantic interpretation before cross-conversation synthesis  
**Parent capability:** SI-01–SI-05 semantic analysis  
**Data policy:** Private annotations and real transcripts remain local and untracked

## 1. Purpose

This document defines a reproducible evaluation system for MOSAIC's semantic analysis pipeline. It answers:

1. Which semantic records are correct and useful?
2. Which records are unsupported, incomplete, misattributed, duplicated, or incorrectly classified?
3. Which engineering change is most likely to improve quality?

Schema-valid output is not equivalent to semantically correct output. Evaluation must compare model-produced records with human-reviewed, source-grounded reference annotations.

This pilot is a quality gate before cross-conversation relationship extraction and synthesis. It does not establish that MOSAIC understands every conversation domain or that a small sample is statistically representative.

## 2. Scope

Evaluate the existing episode-level outputs:

- episode summaries, intent summaries, and topic labels;
- interaction observations;
- speaker-attributed assertions;
- observable reasoning/strategy observations;
- decisions and their states;
- knowledge candidates;
- open questions;
- message and attachment evidence references.

Operational properties such as resumability, idempotency, and permission enforcement remain covered by the SI-05 and existing system tests. The evaluation report may consume their test results, but this project must not duplicate the semantic archive worker.

### Non-goals for the pilot

- No cross-conversation synthesis or graph mutation.
- No automatic knowledge promotion or changes to user-confirmed knowledge.
- No model fine-tuning, paid API, cloud evaluation service, or mandatory new dependency.
- No LLM judge as the authoritative grader.
- No dashboard or annotation web application.
- No vector database or new evaluation database.
- No arbitrary code execution from imported data.
- No committing real conversations, private annotations, raw model outputs, secrets, or personal source excerpts.

## 3. Evaluation invariants

1. Every reference case identifies one canonical conversation and one deterministic episode.
2. Each case records a SHA-256 fingerprint of its source artifact and a versioned annotation schema (currently 1.2, including dimension-specific labels and one of six pilot categories).
3. Every reference record has at least one evidence locator.
4. Message evidence must resolve within the selected episode; attachment evidence must resolve to an extraction linked to a message in that episode.
5. Exact evidence spans must be present verbatim in the referenced source text. Any normalization policy must be explicit and tested; the initial implementation uses strict substring matching.
6. Speaker attribution is explicit. Use the canonical `unknown` role when the source does not establish attribution.
7. Explicit and inferred interpretations remain distinct. A model-generated or annotator-inferred statement is never relabelled as source-explicit.
8. Assertions describe what a speaker said; they do not prove the proposition is true.
9. Human reference annotations are created before the reviewer sees the model output. A subset receives independent second review and adjudication.
10. Holdout cases are adjudicated and are not used for prompt or pipeline development.
11. Dataset splits are conversation-level. Episodes from one conversation must never cross development and holdout splits.
12. Evaluation is read-only with respect to operational semantic runs and knowledge records.
13. Evaluation runs record dataset, annotation schema, evaluator, prompt, pipeline, model and output identities where available.
14. Reports disclose sample counts, missing metadata, uncertainty, and limitations. Do not publish an unqualified model ranking from a small sample.
15. Private data stays under the ignored local data directory. Committed fixtures must be synthetic and safe to publish.

## 4. Pilot dataset

Start with 24 permissioned conversations and approximately 48–72 selected episodes. Sampling is stratified across:

| Category | Conversation target | Representative content |
|---|---:|---|
| Technical problem-solving | 4 | Objectives, constraints, alternatives, trade-offs |
| Conceptual learning | 4 | Questions, explanations, misconceptions, corrections |
| Research | 4 | Claims, evidence, uncertainty, findings |
| Debugging | 4 | Failures, hypotheses, tests, outcomes |
| Planning | 4 | Objectives, alternatives, decisions, open questions |
| Everyday conversations | 4 | Preferences, factual statements, practical decisions |

Initial split: 12 development conversations and 12 holdout conversations, balanced by category. This is a pilot-sized diagnostic split, not a statistically powered benchmark. Once holdout results guide development, that holdout is considered consumed; a later release gate needs a newly reserved or newly collected holdout.

Use real, permitted conversations only on the local machine. Public fixtures must be synthetic and must not be reconstructed from private chats.

## 5. Human annotation protocol

### 5.1 Blind first pass

The first annotator reads the original conversation and selected episode without seeing MOSAIC's semantic output. They record:

- the episode's objective and relevant constraints;
- important interaction events and questions;
- claims/assertions and the actual speaker;
- corrections, decisions, alternatives and outcomes;
- important knowledge candidates and unresolved questions;
- explicit versus inferred interpretation;
- exact message or attachment evidence spans;
- important information that is absent or that should not be inferred.

### 5.2 Review and adjudication

A second reviewer independently reviews a subset. Disagreements are resolved and recorded. A case is `adjudicated` only after at least two distinct reviewer IDs have participated; one-reviewer cases may be marked `reviewed` but cannot enter holdout evaluation.

When only one reviewer is available, the development pilot can proceed with that limitation disclosed. Do not claim inter-annotator agreement unless independent labels exist and agreement has actually been calculated.

### 5.3 Annotation record

Each reference record contains:

- stable annotation ID;
- record type matching an existing semantic output category;
- concise content;
- explicit/inferred class;
- speaker role when attribution applies;
- category/state label when relevant;
- importance: critical, important, or supplementary;
- one or more typed source evidence locators.

A case contains a local conversation ID, episode number, exact episode message IDs, source SHA-256, dataset split, pilot category, reviewer IDs and review state. Annotation metadata must not contain raw conversation text unless that text is itself a required evidence excerpt. Keep the dataset private.

## 6. Dataset and split rules

The annotation schema is versioned independently from the semantic output schema. An annotation format change must be explicit and must not silently reinterpret older datasets.

Required validations:

- unique case IDs and record IDs;
- non-empty, well-formed source SHA-256 values;
- unique reviewer IDs;
- valid typed evidence locators;
- evidence IDs restricted to the selected episode, whose complete message-ID set is stored in the case and compared exactly with the supplied source mapping;
- exact evidence spans present in source text;
- attachments linked to at least one message in the selected episode;
- consistent split and source fingerprint for all cases belonging to one conversation;
- holdout cases are adjudicated;
- no duplicate conversation assignment across splits.

Private dataset default location: `data/evaluation/semantic/`. The repository's `data/` ignore rule must continue to exclude this directory. Only synthetic fixtures may live under tracked `evals/semantic/fixtures/` or `tests/fixtures/`.

## 7. Metrics

Separate deterministic metrics from human-judged semantic quality.

### 7.1 Structural correctness

- JSON parse and schema validation rates;
- required-field completeness;
- invalid enums and identifiers;
- duplicate references and malformed typed locators.

### 7.2 Evidence correctness

- evidence-reference validity;
- exact-span fidelity;
- evidence precision: whether cited evidence actually supports the associated record;
- evidence coverage: whether required evidence was captured;
- speaker attribution accuracy.

Reference and predicted evidence must be checked against canonical source data, not merely trusted because a model returned an identifier.

### 7.3 Semantic correctness

- per-record-category precision, recall and F1;
- interaction/event label accuracy;
- explicit-versus-inferred classification;
- decision-state accuracy;
- important-information coverage;
- unsupported inference rate;
- duplicate observation rate;
- summary fidelity and coverage using a documented human rubric.

The first implementation must not pretend that lexical overlap alone establishes semantic equivalence. Any semantic match requires an explicit reviewer-approved link between a reference record and a prediction record. The adjudication must cover the complete case and have two distinct reviewers. Each record can be linked at most once, and links cannot cross record types. Unmatched reference records are false negatives; unmatched predictions are false positives. An LLM judge may suggest cases for review but is not the authoritative evaluator.

### 7.4 Operational measures

- inference and evaluation duration;
- input/output size and resource use where available;
- run failures and recoveries;
- repeat-run consistency;
- cost is reported as local resource consumption, not fabricated monetary estimates.

Report per-category and aggregate results with denominators and raw error examples. Report macro-averaged metrics where category sizes differ. Never combine development and holdout scores into one report. Run the evaluator once per split; the report identity records the selected split.

## 8. Provisional pilot gates

These are initial engineering targets, not measured results or universal guarantees:

| Measure | Pilot target |
|---|---:|
| Output schema validity | 100% |
| Evidence references resolve | 100% |
| Exact quotation fidelity | 100% |
| Critical speaker misattributions | 0 |
| Critical privacy or permission violations | 0 |
| Explicit/inferred classification macro-F1 | ≥ 0.85 |
| Important-information recall | ≥ 0.80 |
| High-impact unsupported conclusions | 0 |

A high aggregate score cannot hide a critical provenance, attribution, or privacy failure. Small-sample uncertainty and every critical error must remain visible. Any threshold change requires a written rationale and a new evaluator/configuration version.

## 9. Architecture

Keep the evaluator as a small Python package inside the existing modular monolith:

```text
src/mosaic/evaluation/
    __init__.py
    contracts.py       # strict Pydantic reference-data contracts
    annotations.py     # bounded local dataset loading and source checks
    matching.py        # explicit, auditable reference/prediction matching
    metrics.py         # deterministic metric calculations
    reporting.py       # machine-readable and human-readable reports
    runner.py          # evaluation orchestration; read-only
```

CLI entry point will be `mosaic-eval-semantic`. The evaluator must work offline and must not invoke Ollama. It reads saved semantic outputs; it does not create inference jobs.

Local annotations remain outside Git. Synthetic fixtures demonstrate the format and test edge cases without exposing user material.

## 10. Delivery milestones

| Milestone | Scope | Exit condition |
|---|---|---|
| EV-01 | This specification, invariants, privacy rules, metrics and gates | Scope and acceptance rules are explicit |
| EV-02 | Strict annotation contracts, dataset manifest and validators | Invalid locators, spans, split leakage and unreviewed holdout are rejected |
| EV-03 | Deterministic evidence checks, matching and metrics | Known synthetic cases produce exact expected results |
| EV-04 | Read-only integration with stored semantic runs | Existing runs can be evaluated without inference or database mutation |
| EV-05 | Local human-reviewed 24-conversation pilot | Baseline report and prioritised failure analysis exist |
| EV-06 | Refinement and protected evaluation | Gates pass or remaining blockers are documented; consumed holdout is not reused |

### Initial implementation task order

1. Add strict Pydantic contracts for reference evidence, records, cases and datasets.
2. Add a local dataset loader with a documented size limit and clear validation errors.
3. Add deterministic source evidence validation for message and attachment references.
4. Add synthetic fixtures and negative tests for invalid locators, fabricated spans, attribution omissions, split leakage and holdout review state.
5. Add explicit, two-reviewer adjudication links; no fuzzy or LLM-derived match is accepted automatically.
6. Calculate record precision/recall/F1 by record type and micro/macro aggregates; calculate speaker, interpretation, and per-label accuracy separately.
7. Measure evidence-locator precision/recall only on adjudicated-equivalent pairs; measure source resolvability and exact-span validity separately.

## 11. Verification requirements

Each code slice must pass the repository's established loop:

`typecheck → lint → unit/integration tests → runtime checks where applicable`.

For this offline evaluation package, minimum checks are:

- Ruff lint;
- mypy strict type checking;
- pytest, including negative and boundary cases;
- Python bytecode compilation;
- Python 3.11, 3.12 and 3.13 CI matrix.

No milestone is complete based on files merely being written. Record exact CI run links, test counts and warnings in implementation status.

## 12. Adversarial review

Before accepting each milestone, review from three perspectives:

- **Security attacker:** Can imported text, paths, malformed JSON, hostile attachment metadata or oversized datasets cause unsafe access, data leakage or resource exhaustion?
- **Constrained local user:** Does the workflow remain usable offline, on a modest machine, and without paid APIs?
- **Future maintainer:** Are dataset versions, evaluator behavior, source fingerprints, split rules and failure reasons explicit enough to reproduce a result six months later?

Prefer deleting complexity over adding generic frameworks. No new dependency is justified for the initial contracts and deterministic validation.


## 13. EV-03 matching and scoring semantics

The EV-03 evaluator uses a deliberately conservative human-adjudication protocol:

- A reference/prediction pair is a true positive only when two reviewers explicitly record the pair as semantically equivalent.
- A link is not a certification of attribution, explicit/inferred status, labels, or evidence. Those are separate measurements.
- Every reference and prediction record may appear in at most one link. Links cannot cross record types.
- All case records must have been reviewed. Every unmatched reference record is counted as a false negative; every unmatched prediction record is counted as a false positive.
- Precision, recall and F1 are calculated per record type and as micro-aggregate counts. Macro-F1 is the unweighted mean across record types with reference or prediction support.
- Attribution, interpretation class, and dimension-specific labels are scored only on adjudicated-equivalent pairs.
- Evidence-locator precision/recall compares source locators on adjudicated-equivalent pairs. Evidence validity checks whether predicted locators resolve in the supplied episode/source data. Exact-span validity is a separate literal source-substring check.
- Experiment-result citations are reported as unverifiable in this conversational-source evaluator until a workspace-scoped experiment-result resolver is added. They are not silently counted as valid.
- Each evaluation call selects exactly one split. The evaluator rejects missing or extra predictions for that split and rejects attachment inputs keyed to another split.
- The report identity is a deterministic hash of evaluator/schema versions, selected split, prediction output hashes and metadata, semantic run IDs, reviewers, adjudication protocol versions, and adjudicated links. The evaluator performs no inference, network access, filesystem access, or database mutation.

The report is a reproducible scorecard, not proof of factual truth. A reference says what a human reviewer judged the conversation to contain; it does not independently verify claims made by speakers.


## 14. EV-04 saved-run integration

The saved-run adapter is a read-only boundary between the local semantic database and the deterministic evaluator.

- Every selected case must have an explicit semantic-run ID. The adapter does not guess a latest run or select one by timestamp.
- The run must belong to the same workspace and canonical conversation as the case. Source retention, parse status, storage permission and derivation permission are rechecked at evaluation time.
- The source artifact fingerprint must equal the annotation's source SHA-256. The saved run's output JSON must hash to its stored output SHA-256.
- The exact ordered `episode_messages` membership must match the annotation. The current deterministic segmentation and prompt versions must be supported.
- Canonical message content, strategy-analysis permission and currently eligible attachment extraction inputs are recomputed against the run's stored semantic input hash. A changed message, attachment extraction, prompt/segmentation version or strategy permission blocks scoring.
- Message speaker roles and exact evidence spans are revalidated. Attachment evidence must point to the current extraction and a message in the selected episode.
- The adapter performs only reads. It does not invoke Ollama, create processing jobs, mutate semantic records, write evaluation reports or promote knowledge.
- Integration tests compare counts for semantic runs, semantic observations, semantic evidence, knowledge items, audit events and processing jobs before and after evaluation.

EV-04 passed its source-integrity, permission-revocation and no-mutation integration tests on Python 3.11, 3.12 and 3.13. GitHub Actions run [51995384007](https://github.com/ShreyasGautam01/MOSAIC/actions/runs/51995384007) reported 188 passing backend tests per version, with focused mypy, Ruff, compilation, and frontend typecheck/build all green. A CLI and persisted report history are intentionally separate work.


## 15. EV-05 local pilot preparation and CLI

EV-05 has two stages: safe local preparation and the human annotation/evaluation pilot. The CLI and scaffold generator are implemented. The 24-conversation annotation pilot has not yet been performed.

### 15.1 Pilot categories

Every selected case must be assigned exactly one category:

- technical_problem_solving
- conceptual_learning
- research
- debugging
- planning
- everyday_conversation

Evaluation reports include record-level metrics by category. A category score must be accompanied by its case count and record denominators. Small categories are diagnostic, not statistically conclusive.

### 15.2 Local CLI

Install the editable project with development dependencies:

    pip install -e ".[dev,attachments]"

List existing local workspaces without creating a workspace or changing the database:

    mosaic-eval-semantic workspaces --database .\data\mosaic.sqlite3
    mosaic-eval-semantic episodes --database .\data\mosaic.sqlite3 --workspace-id "<WORKSPACE_ID>" --limit 100
    mosaic-eval-semantic runs --database .\data\mosaic.sqlite3 --workspace-id "<WORKSPACE_ID>" --limit 100

Create a selection manifest under the ignored local data directory. Do not put conversation text in this file. A selection record contains a case ID, conversation ID, episode number, split and pilot category.

    {
      "dataset_id": "semantic-pilot",
      "dataset_version": "1.0.0",
      "cases": [
        {
          "case_id": "technical-01",
          "conversation_id": "<local-conversation-id>",
          "episode_no": 1,
          "split": "development",
          "pilot_category": "technical_problem_solving"
        }
      ]
    }

Prepare the annotation scaffold and validate it:

    mosaic-eval-semantic prepare --database .\data\mosaic.sqlite3 --workspace-id "<WORKSPACE_ID>" --selection .\data\evaluation\semantic\selection.json --output .\data\evaluation\semantic\dataset.json
    mosaic-eval-semantic validate --dataset .\data\evaluation\semantic\dataset.json

Preparation checks workspace ownership, storage and derivation permissions, source retention and parse status. It resolves the exact deterministic episode message IDs and source archive SHA-256. It writes a draft scaffold with empty records and reviewer IDs. It does not copy transcript text, create semantic runs, invoke a model or mutate SQLite. Output must stay under data/evaluation/semantic/, which is ignored by Git. Existing output files are never overwritten.

### 15.3 Human annotation and evaluation inputs

Annotate the dataset manifest locally. For each case, add source-grounded records, exact message or attachment evidence, category-specific labels and reviewer IDs. Holdout annotations must be adjudicated by at least two reviewers.

Create a run-map JSON object mapping every selected case ID to an explicitly selected saved semantic-run ID. Create an adjudication JSON array with one complete two-reviewer adjudication per selected case. The CLI never guesses which run is latest.

The current run command evaluates exactly one split. Keep separate run-map and adjudication files for development and holdout:

    data/evaluation/semantic/
        dataset.json
        runs-development.json
        adjudications-development.json
        runs-holdout.json
        adjudications-holdout.json
        reports/

Run each split separately. Example development command:

    mosaic-eval-semantic run --database .\data\mosaic.sqlite3 --workspace-id "<WORKSPACE_ID>" --dataset .\data\evaluation\semantic\dataset.json --runs .\data\evaluation\semantic\runs-development.json --adjudications .\data\evaluation\semantic\adjudications-development.json --split development --output .\data\evaluation\semantic\reports\development.json

Use the corresponding holdout files and --split holdout for the protected holdout report.

Reports are JSON exports inside the ignored local data directory. The CLI does not store reports in SQLite. The saved-run adapter rechecks current source inputs, permissions, output hashes, prompt and segmentation compatibility, and attachment extraction provenance before scoring.

### 15.4 EV-05 completion boundary

Implemented:
- category-aware selection and annotation contracts;
- read-only selection-to-scaffold preparation;
- local workspace, eligible episode and saved-run inventories, dataset validation and split-specific evaluation commands;
- private output-path enforcement and no-overwrite behavior;
- report aggregation by pilot category;
- CLI tests for scaffold contents, transcript-text exclusion, no database mutation, and a complete saved-run-to-private-report execution.

Still required before claiming the human-reviewed pilot complete:
- select and annotate the 24 permissioned conversations;
- independently review and adjudicate holdout cases;
- produce baseline development and holdout reports;
- analyse error examples and document the highest-impact next fixes.

No empirical extraction-quality result is claimed by this CLI or its synthetic tests.
