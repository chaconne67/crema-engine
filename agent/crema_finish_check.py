"""Krema finish check: hold back the answer that ends a tool-using turn and ask the model once
whether work it can do now remains (주인님 2026-11-30; instruction audit finding 12).

A model that used tools may end its turn by reporting a next step instead of taking it. Before the
answer that ends such a turn reaches the user, the engine keeps it off screen and sends the model
one note only the model sees. The user sees one answer, never the held one and then another.

- The turn's first tool round arms the check (``note_tool_round``). From then on each model
  response's text deltas are buffered instead of streamed (``hold_delta``); a response that calls
  tools shows its text as usual (``release_pending`` before its interim delivery).
- The first answer without tool calls is held (``hold_answer``): its row is typed hidden, the note
  goes in as a synthetic user row, and the turn continues.
- The next response decides: tool calls drop the held answer (``note_tool_round``); exactly
  ``KEEP`` sends the held answer out as the final; any other answer is the final (``resolve``). A stop
  while the model answers the note shows the held answer (``show_held_on_stop``).

Once per user turn (state is keyed by ``_current_turn_id``). ``agent.finish_check: false`` in
config turns it off. Not for subagents or the codex app-server runtime (its own turn loop).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from agent.message_metadata import append_message

logger = logging.getLogger("agent.conversation_loop")

FINISH_CHECK_NOTE = (
    "[System note, not shown to the user: the reply above has not been shown yet.] Before it goes out, "
    "compare it with the user's request. If it says work remains that you can do now with the tools and "
    "permissions you already have (a next step you announced, a check you skipped, a file you said you "
    "would make), do that work now instead of reporting it, then write a new reply. Keep the reply only "
    "when the request is done, or when the next step needs something only the user can give: a decision, "
    "information you cannot find, or approval for an action that is hard to undo or reaches outside this "
    "workspace (pushing, sending, deleting, paying). To keep the reply above as it is, answer with exactly "
    "KEEP and nothing else."
)
KEEP = "KEEP"


@dataclass
class _Check:
    turn_id: str
    phase: str = "armed"  # "armed" → "asked" (note sent) → "done"
    pending: list[str] = field(default_factory=list)  # this response's buffered deltas
    held_parts: list[str] = field(default_factory=list)  # the held answer's deltas
    held_text: str = ""


def finish_check_enabled(config: dict[str, Any] | None = None) -> bool:
    """``agent.finish_check`` from config; on unless set to false."""
    if config is None:
        try:
            from hermes_cli.config import load_config_readonly

            config = load_config_readonly()
        except Exception:
            config = {}
    agent_cfg = config.get("agent") if isinstance(config, dict) else None
    value = agent_cfg.get("finish_check") if isinstance(agent_cfg, dict) else None
    return value if isinstance(value, bool) else True


def _check(agent: Any) -> _Check | None:
    check = getattr(agent, "_crema_finish_check", None)
    if isinstance(check, _Check) and check.turn_id == (getattr(agent, "_current_turn_id", "") or ""):
        return check
    return None


def _deliver(agent: Any, parts: list[str]) -> None:
    for text in parts:
        if agent._deliver_to_stream_callbacks(text):
            agent._record_streamed_assistant_text(text)


def note_tool_round(agent: Any) -> None:
    """A response called tools: show its text, arm the check on the turn's first tool round, and
    drop an answer held for the note (the model went back to work instead of keeping it)."""
    release_pending(agent)
    check = _check(agent)
    if check is None:
        if (getattr(agent, "api_mode", "") != "codex_app_server" and not getattr(agent, "is_subagent", False)
                and finish_check_enabled()):
            agent._crema_finish_check = _Check(turn_id=getattr(agent, "_current_turn_id", "") or "")
    elif check.phase == "asked":
        check.phase, check.held_parts, check.held_text = "done", [], ""


def hold_delta(agent: Any, text: str) -> bool:
    """Buffer a text delta while the check may still hold this response; True when buffered."""
    check = _check(agent)
    if check is None or check.phase == "done":
        return False
    check.pending.append(text)
    return True


def has_pending(agent: Any) -> bool:
    check = _check(agent)
    return bool(check and check.pending)


def release_pending(agent: Any) -> None:
    """Stream this response's buffered text: it is not an answer the check holds."""
    check = _check(agent)
    if check and check.pending:
        parts, check.pending = check.pending, []
        _deliver(agent, parts)


def hold_answer(agent: Any, final_msg: dict[str, Any], final_response: Any, messages: list[dict[str, Any]]) -> bool:
    """Keep the turn's first answer after a tool round off screen and append it as a hidden row;
    the caller appends the note. False (and the answer streams) when the check does not apply."""
    check = _check(agent)
    if check is None or check.phase != "armed" or getattr(agent, "_interrupt_requested", False):
        release_pending(agent)
        return False
    check.phase = "asked"
    check.held_parts, check.pending = check.pending, []
    check.held_text = final_response or ""
    final_msg["display_kind"] = "hidden"
    append_message(messages, final_msg)
    logger.debug("finish check: answer held, note sent")
    return True


def resolve(agent: Any, final_msg: dict[str, Any], final_response: Any) -> Any:
    """The answer after the note: exactly KEEP publishes the held answer (the row shows it, the wire
    keeps KEEP); anything else is the new final. Returns the final response."""
    check = _check(agent)
    if check is None or check.phase != "asked":
        return final_response
    check.phase = "done"
    held_parts, held_text = check.held_parts, check.held_text
    check.held_parts, check.held_text = [], ""
    if (final_response or "").strip() != KEEP or not held_text:
        release_pending(agent)
        return final_response
    check.pending = []
    final_msg.setdefault("api_content", final_msg.get("content"))
    final_msg["content"] = held_text
    _deliver(agent, held_parts)
    return held_text


def show_held_on_stop(agent: Any, messages: list[dict[str, Any]]) -> None:
    """The user stopped the turn while the model answered the note: the held answer is their reply. Its row
    shows and its text streams; the partial answer to the note is dropped (주인님 2026-12-01)."""
    check = _check(agent)
    if check is None or check.phase != "asked":
        return
    held_parts, held_text = check.held_parts, check.held_text
    check.phase, check.pending, check.held_parts, check.held_text = "done", [], [], ""
    row = next((m for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "assistant"
                and m.get("display_kind") == "hidden" and m.get("content") == held_text), None)
    if row is None or not held_text:
        return
    del row["display_kind"]
    _deliver(agent, held_parts)


def is_held_answer(agent: Any, text: Any) -> bool:
    """True while ``text`` is the answer held for the note (a budget exit publishes it)."""
    check = _check(agent)
    return bool(check and check.phase == "asked" and text and text == check.held_text)
