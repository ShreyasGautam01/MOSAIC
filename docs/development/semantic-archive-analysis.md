# Resumable semantic archive analysis

MOSAIC can analyse an imported source one deterministic episode at a time. The command runs in the foreground and uses the local Ollama adapter; it does not start a server-side background worker.

## Requirements

- The source must be imported and retained.
- The provider permission settings must allow local storage and semantic derivation.
- Set `MOSAIC_OLLAMA_MODEL` to a model available in the loopback Ollama instance.
- Review the source and explicitly confirm semantic analysis.

## Start or resume

```powershell
mosaic-analyse-chatgpt <SOURCE_ARTIFACT_ID> --confirm-semantic-analysis
```

Use `--max-episodes 25` to process a bounded batch. MOSAIC pauses at an episode boundary and stores the next cursor in SQLite. Run the same command again to continue.

Use `--new-job` only when you intentionally want a new analysis pass over the same source. This creates new versioned semantic runs rather than reusing the previous job's idempotency keys.

Press Ctrl+C to cancel. Completed episode runs remain stored. The current uncommitted episode is retried when the same command resumes.

## Recovery and guarantees

- The job manifest fixes the source artifact, conversation order, episode counts, prompt version, segmentation version, and strategy-analysis setting.
- A changed source manifest or pipeline configuration requires an explicit `--new-job`.
- Each episode has a deterministic idempotency key within its job.
- Semantic output is persisted transactionally before the job cursor advances.
- If the process stops after persistence but before cursor advancement, resume finds the existing run and advances the cursor without repeating inference or inserting duplicate records.
- A worker lease prevents two local processes from claiming the same active job. A lease that has had no checkpoint for ten minutes can be reclaimed.
- Validation and permission failures stop the job. The last committed episode remains available; rerun the same command after resolving the issue.
- Model-generated knowledge and observations remain candidates until user review.

The current segmentation is the deterministic user-turn boundary heuristic. Semantic topic segmentation, archive-wide cross-conversation synthesis, and retrieval are separate work packages.
