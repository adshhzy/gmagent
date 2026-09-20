"""GF38 browser transport contract; behavioral checks live in the paired .mjs suite."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_both_cards_use_structured_confirmation_not_a_chat_message():
    script = (ROOT / "web/chat-simulator.js").read_text(encoding="utf-8")
    action = script.split("async function handleFormationAction(", 1)[1].split(
        "async function refreshFormationCardScope(", 1)[0]
    assert 'confirm: "确认建群"' not in action
    assert 'if (action === "confirm")' in action  # Old DOM fails closed, never converted into text.
    assert 'data-card-confirmation="participant"' in script
    assert 'data-card-confirmation="legacy"' in script
    assert 'participantEditorScope(instanceId, groupKey, requesterId), "confirm-card"' in script
    assert '/group-formations/${encodeURIComponent(instanceId)}/confirm-card' in script


def test_confirmation_card_assets_have_new_cache_key_and_no_text_confirmation_instruction():
    page = (ROOT / "web/chat-simulator.html").read_text(encoding="utf-8")
    script = (ROOT / "web/chat-simulator.js").read_text(encoding="utf-8")
    assert '/chat-simulator.js?v=20260920-card-confirmation' in page
    assert '输入 <code>确认建群</code>' not in script
    assert 'question.field !== "confirmation"' in script


def test_confirmation_handler_does_not_construct_an_im_message_or_adopt_unscoped_response():
    script = (ROOT / "web/chat-simulator.js").read_text(encoding="utf-8")
    handler = script.split("async function handleFormationCardConfirmation(", 1)[1].split(
        "async function mutateProvisioningPlan(", 1)[0]
    assert "sendWorkflowMessage" not in handler and "buildMessagePayload" not in handler
    assert "adoptMessageResponseSnapshot" not in handler
    assert "cardConfirmationCommands ||= new Map()" in handler
    assert 'if (!current()) return;' in handler
    assert 'outcome?.applied !== true' in handler
