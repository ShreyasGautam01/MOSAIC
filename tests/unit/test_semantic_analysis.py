"""Unit tests for semantic-run identity and replay boundaries."""

from mosaic.services.semantic_analysis import semantic_input_hash


def test_semantic_input_hash_includes_strategy_analysis_configuration() -> None:
    conversation = {
        "id": "conversation-1",
        "title": "A short source conversation",
        "messages": [
            {
                "id": "message-1",
                "sequence_no": 0,
                "role": "user",
                "content_text": "Explain the difference between a process and a thread.",
            }
        ],
    }
    episode = {
        "title": "Process and thread",
        "episode_no": 1,
        "message_ids": ["message-1"],
    }

    without_strategies = semantic_input_hash(
        conversation, episode, include_strategies=False
    )
    with_strategies = semantic_input_hash(
        conversation, episode, include_strategies=True
    )

    assert without_strategies != with_strategies
