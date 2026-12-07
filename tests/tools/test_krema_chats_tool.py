"""Crema: messages between chats through the crema_chats tool (tools/krema_chats_tool.py)."""
import json

from agent import krema_file_turns as turns
from tools.registry import registry
from toolsets import resolve_toolset

A, B = "agent-client-a", "agent-client-b"


class FakeApi:
    _run_statuses = {}

    def _ensure_store(self):
        raise AssertionError("titles come from the sidebar list")


def test_the_tool_lists_and_sends_through_the_registry(monkeypatch):
    import tools.krema_chats_tool  # noqa: F401 — registers the tool

    monkeypatch.setattr(turns, "_api", FakeApi())
    turns.set_chats([{"id": "a", "session": A, "title": "보고서"}, {"id": "b", "session": B, "title": "메일"}])
    turns.set_models([{"model": "gpt-6-luna", "provider": "openai-codex"}, {"model": "claude-opus-5-5", "provider": "anthropic"},
                      {"model": "gpt-6-luna", "provider": "openrouter"}, {"model": "no-provider"}])
    listed = json.loads(registry.dispatch("crema_chats", {"action": "list"}, session_id=A))
    assert listed == {"chats": [{"number": "b", "title": "메일", "project": "", "state": "idle"}]}
    models = json.loads(registry.dispatch("crema_chats", {"action": "models"}, session_id=A))
    assert models == {"models": ["claude-opus-5-5", "gpt-6-luna"]}
    sent = json.loads(registry.dispatch("crema_chats", {"action": "send", "to": "b", "message": "안녕"}, session_id=A))
    assert sent == {"sent_to": "메일"}  # the fixed delivery sentence is the description's (stage5 2026-12-02)
    assert "error" in json.loads(registry.dispatch("crema_chats", {"action": "read", "to": "z"}, session_id=A))
    assert "error" in json.loads(registry.dispatch("crema_chats", {"action": "send", "to": "a", "message": "x"}, session_id=A))
    assert "error" in json.loads(registry.dispatch("crema_chats", {"action": "other"}, session_id=A))


def test_krema_offers_the_tool():
    assert "crema_chats" in resolve_toolset("hermes-api-server")


def test_work_action_dispatches_request_ids_without_exposing_grant_actions(monkeypatch):
    import tools.krema_chats_tool as tool
    from agent import krema_collaboration

    seen = {}

    def create(session_id, to, message, **kwargs):
        seen.update(session_id=session_id, to=to, message=message, **kwargs)
        return {"ok": True, "work": {"request_id": kwargs["request_id"], "message_id": kwargs["message_id"]}}

    monkeypatch.setattr(krema_collaboration, "create", create)
    reply = json.loads(tool.crema_chats({"action": "work", "to": "b", "message": "확인",
                                         "request_id": "r1", "attempt_id": "a1", "message_id": "m1",
                                         "mode": "steer", "kind": "question"}, session_id=A))
    assert reply == {"ok": True, "request_id": "r1", "message_id": "m1"}
    assert seen == {"session_id": A, "to": "b", "message": "확인", "mode": "steer", "kind": "question", "reply_by_message": True,
                    "request_id": "r1", "attempt_id": "a1", "message_id": "m1", "model": "", "revision": None,
                    "requirements": "", "parent_request_id": "", "target_request_id": "",
                    "target_attempt_id": "", "target_message_id": ""}
    actions = registry._tools["crema_chats"].schema["parameters"]["properties"]["action"]["enum"]
    assert "grant" not in actions and "revoke" not in actions
    assert "contacts" in actions and "work" in actions


def test_work_results_keep_only_what_the_next_call_needs(monkeypatch):
    """Not the text just sent, a review's document or the board's own fields (stage5 2026-12-02)."""
    import tools.krema_chats_tool as tool
    from agent import krema_collaboration

    work = {"request_id": "r1", "attempt_id": "a1", "message_id": "m1", "status": "queued", "text": "가" * 4000,
            "sender": A, "recipient": B, "project_id": "p", "revision": {"title": "문서", "content": "본문" * 500}}
    monkeypatch.setattr(krema_collaboration, "create", lambda *a, **k: {"ok": True, "work": work, "duplicate": True})
    reply = json.loads(tool.crema_chats({"action": "work", "to": "b", "message": "확인"}, session_id=A))
    assert reply == {"ok": True, "request_id": "r1", "attempt_id": "a1", "message_id": "m1", "status": "queued",
                     "duplicate": True}
    done = {**work, "status": "completed", "result": "검토 완료", "review": {"verdict": "pass", "findings": []}}
    monkeypatch.setattr(turns, "read", lambda *a: {"chat": "검토", "work": done})
    saved = json.loads(tool.crema_chats({"action": "read", "to": "b", "request_id": "r1"}, session_id=A))
    assert saved == {"chat": "검토", "request_id": "r1", "status": "completed", "result": "검토 완료",
                     "review": {"verdict": "pass", "findings": [], "reviewed_model": ""}}


def test_an_error_carries_what_to_do_next(monkeypatch):
    import tools.krema_chats_tool as tool
    from agent import krema_collaboration

    monkeypatch.setattr(krema_collaboration, "create", lambda *a, **k: {"error": "x", "next": "Ask the user."})
    assert json.loads(tool.crema_chats({"action": "work", "to": "b", "message": "확인"}, session_id=A)) == {
        "error": "x", "next": "Ask the user."}


def test_without_session_collaboration_the_tool_offers_no_contacts_or_work(monkeypatch):
    """Jabis: the theme has no session_collaboration, so neither the actions nor their fields are offered."""
    import tools.krema_chats_tool  # noqa: F401 — registers the tool

    overrides = registry.get_entry("crema_chats").dynamic_schema_overrides
    monkeypatch.setattr(turns, "_collaboration_enabled", lambda: True)
    assert overrides() == {}
    assert "contacts:" in registry.get_schema("crema_chats")["description"]
    monkeypatch.setattr(turns, "_collaboration_enabled", lambda: False)
    plain = overrides()
    assert plain["parameters"]["properties"]["action"]["enum"] == ["list", "models", "send", "start", "read", "close",
                                                                  "hand_over"]
    assert set(plain["parameters"]["properties"]) == {"action", "to", "role", "message", "model", "reasoning"}
    assert "contacts" not in plain["description"] and "request_id" not in plain["description"]
    assert plain["description"].startswith("Message, start or read the user's other chats (search: session_search).")
    # The shared schema is untouched.
    assert "work" in registry.get_schema("crema_chats")["parameters"]["properties"]["action"]["enum"]
