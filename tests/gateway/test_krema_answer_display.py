"""A finished run writes how its turn ended and its answer's display info on the turn's rows (redesign stage 3)."""
import pytest

from gateway.krema_answer_display import TurnDisplay, answer_display, turn_end, turn_rows
from persistence.conversation.messages import NewMessage
from persistence.conversation.sessions import NewSession
from persistence_assembly import open_persistence, profile_scope


def test_answer_display_takes_end_lines_model_and_context():
    result = {"final_response": "옮겼습니다.", "pre_transform_response": "옮겼습니다.\nNEXT_INPUT: 커밋해 줘"}
    usage = {"context_tokens": 1200, "context_threshold": 64000, "input_tokens": 9}
    assert answer_display(result, usage, {"provider": "openai-codex", "model": "gpt-5.5"}) == {
        "krema_end_lines": "NEXT_INPUT: 커밋해 줘", "krema_runtime": {"provider": "openai-codex", "model": "gpt-5.5"},
        "krema_context": {"used": 1200, "max": 64000}}
    assert answer_display({"final_response": "답"}, {}, {}) == {}


def test_a_held_turn_gets_the_end_lines_its_hook_took_out():
    from gateway.session_api_turn import api_execution
    from krema_engine import drop_next_input
    token = api_execution.set({"run_id": "run_held", "krema_input_id": "q1"})
    try:
        assert drop_next_input("옮겼습니다.\nCHAT_TITLE: 이사\nNEXT_INPUT: 커밋해 줘", session_id="") == "옮겼습니다."
    finally:
        api_execution.reset(token)
    drop_next_input("밖의 답\nNEXT_INPUT: 무시", session_id="")  # not inside a run: nothing kept
    held = {"final_response": "옮겼습니다.", "pre_transform_response": None}
    assert answer_display(held, {}, {}, "run_other") == {}
    assert answer_display(held, {}, {}, "run_held") == {"krema_end_lines": "CHAT_TITLE: 이사\nNEXT_INPUT: 커밋해 줘"}
    assert answer_display(held, {}, {}, "run_held") == {}


def test_turn_end_names_how_the_turn_ended():
    assert turn_end("completed") == {"status": "completed"}
    assert turn_end("cancelled", error="stopped") == {"status": "stopped"}
    assert turn_end("failed", error="HTTP 500", reason="server_error") == {
        "status": "failed", "error": "HTTP 500", "reason": "server_error"}
    assert turn_end("interrupted") == {"status": "restarted"}


def _turn(run_id, *rows):
    return [{"role": "user", "content": "q", "display_metadata": {"submission_id": run_id}}, *rows]


def test_turn_rows_skip_held_answers_notes_and_failure_boundaries():
    rows = _turn("run_1",
                 {"role": "assistant", "content": "", "tool_calls": [{"id": "c"}]},
                 {"role": "tool", "content": "ok"},
                 {"role": "assistant", "content": "held", "display_kind": "hidden"},
                 {"role": "user", "content": "note", "display_kind": "hidden"},
                 {"role": "user", "content": "steer", "display_kind": "steer"},
                 {"role": "user", "content": "from another chat", "display_kind": "peer_message"},
                 {"role": "assistant", "content": "final"},
                 {"role": "assistant", "content": "Your request was not processed.", "display_kind": "failed_turn"})
    question, answer = turn_rows([{"role": "user", "content": "earlier"}, *rows,
                                  {"role": "user", "content": "next"}, {"role": "assistant", "content": "later"}], "run_1")
    assert question["display_metadata"]["submission_id"] == "run_1" and answer["content"] == "final"
    assert turn_rows(_turn("run_1", {"role": "assistant", "content": "x", "display_kind": "failed_turn"}),
                     "run_1")[1] is None
    assert turn_rows(_turn("run_1"), "run_2") == (None, None)


@pytest.fixture
def store(tmp_path):
    db = open_persistence(profile_scope(home=tmp_path))
    db.sessions.create(NewSession(session_id="s1", source="api_server"))
    yield db
    db.close()


def test_record_writes_both_rows_and_a_late_translation_merges(store):
    for row in _turn("run_1", {"role": "assistant", "content": "", "reasoning": "Let me check.\n\n확인합니다.",
                               "tool_calls": [{"id": "c", "type": "function", "function": {"name": "x", "arguments": "{}"}}]},
                     {"role": "tool", "content": "ok", "tool_call_id": "c"}, {"role": "assistant", "content": "final"}):
        store.messages.append("s1", NewMessage.from_live(row))
    turn = TurnDisplay("run_1")
    turn.thought("Let me check.", "확인해 볼게요.")
    turn.record(store, "s1", {"status": "completed"}, {"krema_end_lines": "NEXT_INPUT: 다음"})
    turn.thought("Done.", "끝났어요.")
    rows = store.messages.read_transcript("s1")
    assert rows[0].display_metadata == {"submission_id": "run_1", "krema_end": {"status": "completed"}}
    assert rows[3].display_metadata == {"krema_end_lines": "NEXT_INPUT: 다음", "krema_thoughts": [
        {"raw": "Let me check.", "text": "확인해 볼게요."}, {"raw": "Done.", "text": "끝났어요."}]}
    assert rows[1].display_metadata is None


def test_a_turn_without_an_answer_still_gets_its_end(store):
    for row in _turn("run_1", {"role": "assistant", "content": "Your request was not processed.",
                               "display_kind": "failed_turn"}):
        store.messages.append("s1", NewMessage.from_live(row))
    TurnDisplay("run_1").record(store, "s1", turn_end("failed", error="HTTP 500"), {"krema_runtime": {"model": "m"}})
    rows = store.messages.read_transcript("s1")
    assert rows[0].display_metadata["krema_end"] == {"status": "failed", "error": "HTTP 500"}
    assert rows[1].display_metadata is None


@pytest.mark.asyncio
async def test_the_run_end_writes_through_the_open_store_and_never_opens_one(tmp_path, store):
    from types import SimpleNamespace

    from gateway.config import PlatformConfig
    from gateway.krema_answer_display import record_turn_display
    from gateway.platforms.api_server import APIServerAdapter
    from hermes_constants import get_hermes_home

    for row in _turn("run_1", {"role": "assistant", "content": "final"}):
        store.messages.append("s1", NewMessage.from_live(row))
    run = SimpleNamespace(request_profile=None, session_id="s1", run_id="run_1")
    adapter = APIServerAdapter(PlatformConfig(enabled=True))
    # No store open for this home: nothing is written and none is opened (a stop's cleanup waits for this).
    await record_turn_display(adapter, run, TurnDisplay("run_1"), {"status": "stopped"}, {})
    assert adapter._home_stores == {} and store.messages.read_transcript("s1")[0].display_metadata == {
        "submission_id": "run_1"}
    adapter._home_stores[str(get_hermes_home())] = store
    await record_turn_display(adapter, run, TurnDisplay("run_1"), {"status": "stopped"}, {"krema_runtime": {"model": "m"}})
    rows = store.messages.read_transcript("s1")
    assert rows[0].display_metadata["krema_end"] == {"status": "stopped"}
    assert rows[1].display_metadata == {"krema_runtime": {"model": "m"}}
