from __future__ import annotations

import pytest

from mosaic.semantic.episode_analysis import build_episode_analysis_prompt


def _conversation() -> dict:
    return {
        "title": "SQLite indexing",
        "messages": [
            {"id": "m1", "sequence_no": 0, "role": "user", "content_text": "How should I index this table?"},
            {"id": "m2", "sequence_no": 1, "role": "assistant", "content_text": "Inspect the query plan first."},
            {"id": "m3", "sequence_no": 2, "role": "user", "content_text": "Why?"},
        ],
    }


def _episode(ids: list[str] | None = None) -> dict:
    return {
        "episode_no": 1,
        "title": "SQLite indexing",
        "message_ids": ids or ["m1", "m2"],
    }


def test_episode_prompt_contains_only_selected_source_messages() -> None:
    prompt, report = build_episode_analysis_prompt(
        _conversation(), _episode(), include_strategies=False
    )
    assert '"message_id": "m1"' in prompt
    assert '"message_id": "m2"' in prompt
    assert '"message_id": "m3"' not in prompt
    assert report["message_count"] == 2


def test_episode_prompt_marks_strategy_analysis_disabled() -> None:
    prompt, _ = build_episode_analysis_prompt(
        _conversation(), _episode(), include_strategies=False
    )
    assert "Return an empty reasoning_observations array" in prompt


def test_episode_prompt_enables_observable_reasoning_only_when_permitted() -> None:
    prompt, _ = build_episode_analysis_prompt(
        _conversation(), _episode(), include_strategies=True
    )
    assert "Observable reasoning analysis is enabled" in prompt
    assert "hidden chain-of-thought" in prompt


def test_episode_prompt_rejects_missing_message_reference() -> None:
    with pytest.raises(ValueError, match="outside this conversation"):
        build_episode_analysis_prompt(
            _conversation(), _episode(["m1", "not-real"]), include_strategies=False
        )


def test_episode_prompt_rejects_duplicate_message_reference() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        build_episode_analysis_prompt(
            _conversation(), _episode(["m1", "m1"]), include_strategies=False
        )


def test_episode_prompt_rejects_noncanonical_message_order() -> None:
    with pytest.raises(ValueError, match="canonical source order"):
        build_episode_analysis_prompt(
            _conversation(), _episode(["m2", "m1"]), include_strategies=False
        )


def test_episode_prompt_rejects_oversized_message_instead_of_truncating() -> None:
    conversation = _conversation()
    conversation["messages"][0]["content_text"] = "x" * 12_001
    with pytest.raises(ValueError, match="exceeds the 12000-character"):
        build_episode_analysis_prompt(
            conversation, _episode(["m1"]), include_strategies=False
        )


def test_episode_prompt_redacts_secrets_before_model_input() -> None:
    secret = "ghp_" + "A" * 36
    conversation = _conversation()
    conversation["messages"][0]["content_text"] = f"Review this token: {secret}"
    prompt, report = build_episode_analysis_prompt(
        conversation, _episode(["m1"]), include_strategies=False
    )
    assert secret not in prompt
    assert "[REDACTED:github_token]" in prompt
    assert report["redactions_count"] == 1
    assert report["detected_secret_types"] == ["github_token"]
