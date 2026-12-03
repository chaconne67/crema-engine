"""Crema: one chat sends a message to another of the user's chats, starts a new chat under itself with one, reads
a chat's latest reply, or closes a chat it started (agent/crema_file_turns.py keeps the mailbox; the app hands a message over). Codex's way
between chats (send_message_to_thread, spawn, read_thread)."""
from __future__ import annotations

import json
from typing import Any, Dict

from tools.registry import registry, tool_error


def crema_chats(args: Dict[str, Any], session_id: str = "", tool_call_id: str = "", **_: Any) -> str:
    from agent import crema_file_turns

    action = args.get("action")
    if action == "list":
        return json.dumps({"chats": crema_file_turns.chats(session_id)}, ensure_ascii=False)
    if action == "models":
        return json.dumps({"models": crema_file_turns.models()}, ensure_ascii=False)
    if action == "contacts":
        from agent.crema_work_contacts import contacts
        result = contacts(session_id, topic=args.get("topic", ""), path=args.get("path", ""))
        return tool_error(result["error"]) if isinstance(result, dict) and "error" in result else json.dumps(result, ensure_ascii=False)
    if action == "send":
        from agent.crema_collaboration import send_compatible
        import uuid
        message_id = args.get("message_id") or (
            uuid.uuid5(uuid.NAMESPACE_URL, f"crema-tool:{session_id}:{tool_call_id}").hex if tool_call_id else "")
        result = send_compatible(session_id, args.get("to", ""), args.get("message", ""),
                                 mode=args.get("mode", "steer"), kind=args.get("kind") or
                                 ("request" if args.get("mode") == "interrupt" else "message"),
                                 reply_to=args.get("reply_to", ""), request_id=args.get("request_id", ""), attempt_id=args.get("attempt_id", ""),
                                 message_id=message_id,
                                 target_request_id=args.get("target_request_id", ""),
                                 target_attempt_id=args.get("target_attempt_id", ""),
                                 target_message_id=args.get("target_message_id", ""))
    elif action == "work":
        from agent.crema_collaboration import create
        kind = args.get("kind", "request")
        if args.get("mode") == "steer" and kind == "request" and not (args.get("request_id") or args.get("model")):
            kind = "message"
        result = create(session_id, args.get("to", ""), args.get("message", ""),
                        mode=args.get("mode", "queue"), kind=kind, reply_by_message=True,
                        request_id=args.get("request_id", ""), attempt_id=args.get("attempt_id", ""),
                        message_id=args.get("message_id", ""), model=args.get("model", ""),
                        revision=args.get("revision"), requirements=args.get("requirements", ""),
                        parent_request_id=args.get("parent_request_id", ""),
                        **({"reply_to": args["reply_to"]} if args.get("reply_to") else {}),
                        target_request_id=args.get("target_request_id", ""),
                        target_attempt_id=args.get("target_attempt_id", ""),
                        target_message_id=args.get("target_message_id", ""))
    elif action == "start":
        result = crema_file_turns.start(session_id, args.get("role", ""), args.get("message", ""),
                                        args.get("model", ""), args.get("reasoning", ""))
    elif action == "read":
        result = crema_file_turns.read(session_id, args.get("to", ""), args.get("request_id", ""))
    elif action == "close":
        result = crema_file_turns.close(session_id, args.get("to", ""))
    elif action == "hand_over":
        result = crema_file_turns.hand_over(session_id, args.get("to", ""))
    else:
        return tool_error("action must be list, models, contacts, send, work, start, read, close or hand_over")
    if "error" in result:
        return tool_error(result["error"], **({"next": result["next"]} if result.get("next") else {}))
    return json.dumps(_brief(result), ensure_ascii=False)


# Crema: what the next call needs (read, a follow-up send, interrupt), not the text just sent, a review's whole
# document or the board's own fields; the fixed delivery sentence repeats the description (stage5 2026-12-02).
WORK_FIELDS = ("request_id", "attempt_id", "message_id", "status")


def _brief(result: Dict[str, Any]) -> Dict[str, Any]:
    work = result.get("work")
    if isinstance(work, dict) and "chat" in result:  # read with request_id: the saved result
        from agent.crema_collaboration import _result_payload
        review = _result_payload(work)[1]
        return {"chat": result["chat"], "request_id": work.get("request_id"), "status": work.get("status"),
                "result": work.get("result") or "",
                **({"waiting_reason": work["waiting_reason"]} if work.get("waiting_reason") else {}),
                **({"review": review} if review else {})}
    if isinstance(work, dict):  # send (request-scoped) and work
        return {"ok": result.get("ok", True), **{key: work[key] for key in WORK_FIELDS if key in work},
                **({"duplicate": True} if result.get("duplicate") else {})}
    return {key: value for key, value in result.items() if key != "delivery"}


# Crema: Jabis has no session collaboration (theme feature session_collaboration, read as crema_file_turns reads it),
# so its chats get neither contacts and work nor their fields (stage5 2026-12-02).
COLLABORATION_ONLY = ("contacts", "work")
COLLABORATION_FIELDS = ("topic", "path", "mode", "reply_to", "kind", "attempt_id", "message_id", "revision",
                        "requirements", "request_id", "parent_request_id", "target_request_id", "target_attempt_id",
                        "target_message_id")
LEAD = ("Message, start or read the user's other chats (search: session_search). list: the chats this chat works with "
        "(number, title, project, state, started_by). models: the models a chat you start may use. send: reaches the "
        "chat in its current reply or as its next turn. start: opens a child chat in the sidebar, named by its role, "
        "which starts on message right away; split work this way when a part runs better on its own. If another chat started this chat, send "
        "it your result once with send. Send more work to a started chat instead of starting another (this brings a "
        "closed one back). ")
READ = "read: a chat's latest reply{saved}; read instead of asking a chat to send what it found. "
TAIL = ("close: archive a chat this chat started, with its children; not while it is replying. hand_over: let a chat "
        "waiting for a file this chat changed take it now, uncommitted changes included; then do not change that file "
        "until that chat is done with it. ")
COLLABORATION = ("contacts: before editing a file or deciding in an area another chat may own, find the responsible "
                 "chat by path or topic. work: a tracked request (a result to wait for, a required model, a document "
                 "review) to a chat that contacts shows with can_contact; use send for conversation. ")
USAGE = "Each message and each started chat counts toward the user's model usage."
DESCRIPTION = LEAD + READ.format(saved=", or the saved result of request_id") + TAIL + COLLABORATION + USAGE
PLAIN_DESCRIPTION = LEAD + READ.format(saved="") + TAIL + USAGE
_STRING = {"type": "string"}
PARAMETERS = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["list", "models", "contacts", "send", "work", "start", "read", "close", "hand_over"]},
    "to": {"type": "string", "description": "Chat number from list or contacts."},
    "topic": {"type": "string", "description": "contacts: the work or decision area."},
    "path": {"type": "string", "description": "contacts: a file to find the owner of."},
    "role": {"type": "string", "description": "start: its part of the work, up to 20 characters, in the user's language "
                                              "(e.g. '자료 조사')."},
    "message": {"type": "string", "description": "send, start, work: complete on its own; up to 20000 characters (put "
                                                 "longer material in a file)."},
    "mode": {"type": "string", "enum": ["queue", "steer", "interrupt"],
             "description": "send, work: steer = into its current reply (send's default); queue = after that reply "
                            "(work's default); interrupt = stop the run of work this chat gave it, only when the user "
                            "asked: the run ends unfinished (needs target_*)."},
    "reply_to": {"type": "string", "description": "The message ID you answer."},
    "kind": {"type": "string", "enum": ["request", "question", "answer", "result", "review"],
             "description": "send, work: leave out for a plain message (send) or a task (work); question asks and "
                            "waits for an answer; answer replies to a question; result, with reply_to, is an "
                            "assignment's final result; review (work) asks for a document review."},
    "attempt_id": {"type": "string", "description": "work: the same ID only to retry the same run."},
    "message_id": {"type": "string", "description": "The same ID to resend a delivery."},
    "model": {"type": "string", "description": "start: one from models: a lighter one for clear-step work (collecting, "
                                               "checking against a rule, running tests); leave out for judgment or "
                                               "design. work: the model it must use."},
    "revision": {"oneOf": [_STRING, {"type": "object", "properties": {"title": _STRING, "content": _STRING},
                                     "required": ["title", "content"]}],
                 "description": "work review: the exact version: an ID, or its title and full content."},
    "requirements": {"type": "string", "description": "work review: what to check."},
    "request_id": {"type": "string", "description": "read: the request whose result to read. send, work: the same ID "
                                                    "for one task's follow-ups (from 협업 시작 when given)."},
    "parent_request_id": {"type": "string", "description": "work: the request this subtask belongs to, if this chat "
                                                           "has several."},
    "target_request_id": {"type": "string", "description": "interrupt: request_id of the work to stop."},
    "target_attempt_id": {"type": "string", "description": "interrupt: attempt_id of the work to stop."},
    "target_message_id": {"type": "string", "description": "interrupt: message_id of the work to stop."},
    "reasoning": {"type": "string", "enum": ["low", "medium", "high", "xhigh"],
                  "description": "start: thinking effort; leave out for this chat's."},
}, "required": ["action"]}


def _plain_parameters() -> Dict[str, Any]:
    properties = {key: dict(value) for key, value in PARAMETERS["properties"].items() if key not in COLLABORATION_FIELDS}
    properties["action"]["enum"] = [a for a in properties["action"]["enum"] if a not in COLLABORATION_ONLY]
    properties["to"]["description"] = "Chat number from list."
    properties["message"]["description"] = "send, start: complete on its own; up to 20000 characters (put longer material in a file)."
    properties["model"]["description"] = ("start: one from models: a lighter one for clear-step work (collecting, "
                                          "checking against a rule, running tests); leave out for judgment or design.")
    return {"type": "object", "properties": properties, "required": ["action"]}


def _schema_overrides() -> Dict[str, Any]:
    from agent.crema_file_turns import _collaboration_enabled
    return {} if _collaboration_enabled() else {"description": PLAIN_DESCRIPTION, "parameters": _plain_parameters()}


registry.register(
    name="crema_chats", toolset="crema_chats", emoji="💬",
    schema={"name": "crema_chats", "description": DESCRIPTION, "parameters": PARAMETERS},
    handler=crema_chats,
    dynamic_schema_overrides=_schema_overrides,
)
