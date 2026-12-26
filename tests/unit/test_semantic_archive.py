from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from mosaic.config import Settings
from mosaic.db.database import Database
from mosaic.repositories import ensure_default_workspace
from mosaic.services import chatgpt_archive_import, semantic_archive
from mosaic.semantic.ollama import LocalModelUnavailable
from mosaic.semantic.contracts import EpisodeAnalysisSubmission


def _import_source(
    database: Database,
    settings: Settings,
    archive_bytes: bytes,
    *,
    allow_semantic_analysis: bool = True,
) -> tuple[str, str]:
    workspace_id = ensure_default_workspace(database)
    archive_path = settings.data_dir.parent / "semantic-fixture.zip"
    archive_path.write_bytes(archive_bytes)
    outcome = chatgpt_archive_import.execute_chatgpt_archive_import(
        database,
        settings,
        workspace_id=workspace_id,
        archive_path=archive_path,
        confirm_local_storage=True,
        enable_local_indexing=False,
        enable_semantic_analysis=allow_semantic_analysis,
        enable_strategy_analysis=allow_semantic_analysis,
    )
    return workspace_id, outcome.source_artifact_id


def _run(database, settings, workspace_id, source_artifact_id, **kwargs):
    return asyncio.run(
        semantic_archive.execute_semantic_archive_analysis(
            database,
            replace(settings, ollama_model="fixture-local-model"),
            workspace_id=workspace_id,
            source_artifact_id=source_artifact_id,
            confirm_semantic_analysis=True,
            **kwargs,
        )
    )


def test_semantic_archive_job_processes_episodes_and_is_idempotent(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch,
) -> None:
    workspace_id, source_id = _import_source(database, settings, chatgpt_zip)
    calls = {"count": 0}

    async def fake_analyse(_settings, _prompt):
        calls["count"] += 1
        return EpisodeAnalysisSubmission(episode_summary="A deterministic episode summary.")

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", fake_analyse)
    first = _run(database, settings, workspace_id, source_id)

    assert first.status == "completed"
    assert first.completed_episodes == 2
    assert first.total_episodes == 2
    assert first.new_runs == 2
    assert first.replayed_runs == 0
    assert first.progress == 1.0
    assert calls["count"] == 2

    repeated = _run(database, settings, workspace_id, source_id)
    assert repeated.job_id == first.job_id
    assert repeated.status == "completed"
    assert calls["count"] == 2
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0] == 2


def test_semantic_archive_resumes_after_model_failure_without_duplicate_runs(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch,
) -> None:
    workspace_id, source_id = _import_source(database, settings, chatgpt_zip)
    calls = {"count": 0}

    async def interrupted_analyse(_settings, _prompt):
        calls["count"] += 1
        if calls["count"] == 2:
            raise LocalModelUnavailable("synthetic local inference interruption")
        return EpisodeAnalysisSubmission(episode_summary="First episode was committed.")

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", interrupted_analyse)
    with pytest.raises(semantic_archive.SemanticArchiveAnalysisError, match="synthetic local"):
        _run(database, settings, workspace_id, source_id)

    with database.connect() as connection:
        rows = connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0]
        job = connection.execute(
            """SELECT status,payload_json FROM processing_jobs
               WHERE job_type='semantic_archive_analysis' AND entity_id=?""",
            (source_id,),
        ).fetchone()
    assert rows == 1
    assert job["status"] == "failed"

    async def recovered_analyse(_settings, _prompt):
        calls["count"] += 1
        return EpisodeAnalysisSubmission(episode_summary="Second episode was committed.")

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", recovered_analyse)
    resumed = _run(database, settings, workspace_id, source_id)

    assert resumed.status == "completed"
    assert resumed.completed_episodes == 2
    assert resumed.new_runs == 2
    assert calls["count"] == 3
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0] == 2


def test_semantic_archive_recovers_persisted_episode_when_checkpoint_was_interrupted(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch,
) -> None:
    workspace_id, source_id = _import_source(database, settings, chatgpt_zip)
    calls = {"count": 0}
    checkpoint = semantic_archive.checkpoint_semantic_archive_analysis_job
    interrupted = {"done": False}

    async def fake_analyse(_settings, _prompt):
        calls["count"] += 1
        return EpisodeAnalysisSubmission(episode_summary="Persist before cursor advancement.")

    def fail_checkpoint_once(*args, **kwargs):
        if not interrupted["done"]:
            interrupted["done"] = True
            raise RuntimeError("synthetic crash after semantic persistence")
        return checkpoint(*args, **kwargs)

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", fake_analyse)
    monkeypatch.setattr(
        semantic_archive, "checkpoint_semantic_archive_analysis_job", fail_checkpoint_once
    )
    with pytest.raises(semantic_archive.SemanticArchiveAnalysisError, match="synthetic crash"):
        _run(database, settings, workspace_id, source_id)

    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0] == 1

    monkeypatch.setattr(
        semantic_archive, "checkpoint_semantic_archive_analysis_job", checkpoint
    )
    resumed = _run(database, settings, workspace_id, source_id)

    assert resumed.status == "completed"
    assert resumed.completed_episodes == 2
    assert resumed.replayed_runs == 1
    assert resumed.new_runs == 1
    assert calls["count"] == 2
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0] == 2


def test_semantic_archive_episode_budget_pauses_and_resumes(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch,
) -> None:
    workspace_id, source_id = _import_source(database, settings, chatgpt_zip)
    calls = {"count": 0}

    async def fake_analyse(_settings, _prompt):
        calls["count"] += 1
        return EpisodeAnalysisSubmission(episode_summary="One bounded episode.")

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", fake_analyse)
    partial = _run(database, settings, workspace_id, source_id, max_episodes=1)

    assert partial.status == "queued"
    assert partial.completed_episodes == 1
    assert partial.progress == 0.5
    assert calls["count"] == 1

    complete = _run(database, settings, workspace_id, source_id)
    assert complete.job_id == partial.job_id
    assert complete.status == "completed"
    assert complete.completed_episodes == 2
    assert calls["count"] == 2


def test_semantic_archive_requires_source_derivation_permission(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
    monkeypatch,
) -> None:
    workspace_id, source_id = _import_source(
        database, settings, chatgpt_zip, allow_semantic_analysis=False
    )
    called = {"value": False}

    async def unexpected_analyse(_settings, _prompt):
        called["value"] = True
        return EpisodeAnalysisSubmission(episode_summary="Must not run.")

    monkeypatch.setattr(semantic_archive, "analyse_episode_with_ollama", unexpected_analyse)
    with pytest.raises(PermissionError, match="permission"):
        _run(database, settings, workspace_id, source_id)
    assert not called["value"]
    with database.connect() as connection:
        assert connection.execute(
            """SELECT COUNT(*) FROM processing_jobs
               WHERE job_type='semantic_archive_analysis'"""
        ).fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM semantic_runs").fetchone()[0] == 0


def test_semantic_archive_rejects_concurrent_worker_claim(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
) -> None:
    workspace_id, source_id = _import_source(database, settings, chatgpt_zip)
    from mosaic.repositories import (
        begin_semantic_archive_analysis_job,
        create_semantic_archive_analysis_job,
    )

    job_id, completed = create_semantic_archive_analysis_job(
        database,
        workspace_id=workspace_id,
        source_artifact_id=source_id,
        prompt_version="episode_semantic_prompt_v2",
        segmentation_version="user_turn_boundary_v1",
        pipeline_version="semantic_archive_episode_v1",
        include_strategies=True,
    )
    assert not completed
    begin_semantic_archive_analysis_job(
        database, workspace_id=workspace_id, job_id=job_id
    )
    with pytest.raises(RuntimeError, match="already active"):
        begin_semantic_archive_analysis_job(
            database, workspace_id=workspace_id, job_id=job_id
        )

def test_semantic_archive_requires_local_model_before_creating_job(
    database: Database,
    settings: Settings,
    chatgpt_zip: bytes,
) -> None:
    workspace_id, source_id = _import_source(database, settings, chatgpt_zip)
    with pytest.raises(
        semantic_archive.SemanticArchiveAnalysisError,
        match="No local model is configured",
    ):
        asyncio.run(
            semantic_archive.execute_semantic_archive_analysis(
                database,
                settings,
                workspace_id=workspace_id,
                source_artifact_id=source_id,
                confirm_semantic_analysis=True,
            )
        )
    with database.connect() as connection:
        count = connection.execute(
            """SELECT COUNT(*) FROM processing_jobs
               WHERE job_type='semantic_archive_analysis'"""
        ).fetchone()[0]
    assert count == 0
