"""The question's Krema id and screen display ride its admission to the user row the turn stores."""
from types import SimpleNamespace

import pytest

from gateway.krema_display import admit_krema_display
from gateway.session_api_turn import admit_api_turn
from tests.gateway.session_claims import claim

DISPLAY = {"text": "보고서 정리해 줘", "attachments": [{"id": "media-1", "name": "a.png", "kind": "image"}],
           "origin": "chat", "from": {"chat": "c1", "title": "다른 대화"}}


@pytest.mark.asyncio
async def test_the_user_row_carries_the_question_id_and_display(api, owner):
    from gateway.run_turn_persistence import GatewayTurnPersistenceMixin
    from gateway.session_finite import execute_finite_admission
    from gateway.session_results import execution_result

    def stored(event):
        prepared = SimpleNamespace(persist_user_message=None, message_text=event.text, persist_user_timestamp=None,
                                   persist_user_display_kind=None, persistence_owner=None)
        return GatewayTurnPersistenceMixin._hmwa_user_transcript_entry(event, prepared, 0.0).get("display_metadata", {})

    _, ref, row = admit_api_turn(api, session_id="display", active_run_id="run_1", krema_input_id="input-1",
                                 krema_display=DISPLAY, user_message="보고서 정리해 줘\n\n[안내] 끝줄", conversation_history=[])
    assert row["payload"]["api_turn_v1"]["krema_display"] == DISPLAY
    seen = []

    async def handle(event):
        # A follow-up on the same task is another input: it never inherits the question's id or display.
        stray = SimpleNamespace(message_id="other", internal=False, metadata={}, text="stray")
        seen.append((stored(event), stored(stray)))
        execution_result.get()["result"] = {"final_response": "ok"}
        return "ok"
    owner.runner._handle_message = handle
    assert await execute_finite_admission(owner, ref, claim(owner, ref, row)) == "ok"
    assert seen == [({"submission_id": "run_1", "krema_input_id": "input-1", "krema_display": DISPLAY}, {})]


def test_a_turn_without_krema_fields_stores_only_the_submission_id(api, owner):
    _, _, row = admit_api_turn(api, session_id="plain", active_run_id="run_2", user_message="hi", conversation_history=[])
    assert "krema_display" not in row["payload"]["api_turn_v1"]


@pytest.mark.parametrize("value", [
    {}, {"preview": "x"}, {"text": 1}, {"from": "c1"},
    {"attachments": [{"name": "a.png", "kind": "image", "preview": "data:image/png;base64,AAAA"}]},
    {"attachments": [{"name": "a.png"}]}, {"text": "가" * 16385},
])
def test_display_refuses_what_the_record_should_not_hold(value):
    with pytest.raises(ValueError):
        admit_krema_display(value)


def test_display_keeps_what_was_sent():
    assert admit_krema_display(DISPLAY) is DISPLAY
