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


def test_semantic_input_hash_includes_attachment_extraction_content_and_identity() -> None:
    conversation = {
        "id": "conversation-1",
        "title": "Attachment provenance",
        "messages": [{
            "id": "message-1",
            "sequence_no": 0,
            "role": "user",
            "content_text": "Review the attached note.",
        }],
    }
    episode = {
        "title": "Attachment provenance",
        "episode_no": 1,
        "message_ids": ["message-1"],
    }
    attachment = {
        "asset_id": "asset-1",
        "extraction_id": "extraction-1",
        "extraction_link_id": "link-1",
        "extractor_name": "fixture-extractor",
        "extractor_version": "fixture-v1",
        "extraction_status": "extracted",
        "extracted_text": "The first extraction.",
        "message_ids": ["message-1"],
        "original_name": "notes.txt",
        "extension": ".txt",
    }
    first = semantic_input_hash(conversation, episode, attachments=[attachment])
    changed_text = {**attachment, "extracted_text": "A revised extraction."}
    second = semantic_input_hash(conversation, episode, attachments=[changed_text])
    changed_message = {**attachment, "message_ids": ["message-2"]}
    third = semantic_input_hash(conversation, episode, attachments=[changed_message])

    assert first != second
    assert first != third


def test_semantic_input_hash_preserves_attachment_prompt_order() -> None:
    conversation = {
        "id": "conversation-order",
        "title": "Attachment ordering",
        "messages": [
            {
                "id": "message-1",
                "sequence_no": 0,
                "role": "user",
                "content_text": "Review both attachments.",
            },
            {
                "id": "message-2",
                "sequence_no": 1,
                "role": "assistant",
                "content_text": "I will review them in order.",
            },
        ],
    }
    episode = {
        "title": "Attachment ordering",
        "episode_no": 1,
        "message_ids": ["message-1", "message-2"],
    }
    first = {
        "asset_id": "asset-a",
        "extraction_id": "extract-a",
        "extraction_link_id": "link-a",
        "extractor_name": "fixture",
        "extractor_version": "v1",
        "extraction_status": "extracted",
        "extracted_text": "First attachment.",
        "message_ids": ["message-1", "message-2"],
        "original_name": "a.txt",
        "extension": ".txt",
    }
    second = {
        **first,
        "asset_id": "asset-b",
        "extraction_id": "extract-b",
        "extraction_link_id": "link-b",
        "extracted_text": "Second attachment.",
        "message_ids": ["message-1"],
        "original_name": "b.txt",
    }

    forward = semantic_input_hash(conversation, episode, attachments=[first, second])
    reverse = semantic_input_hash(conversation, episode, attachments=[second, first])
    reordered_links = semantic_input_hash(
        conversation,
        episode,
        attachments=[{**first, "message_ids": ["message-2", "message-1"]}, second],
    )

    assert forward != reverse
    assert forward != reordered_links
