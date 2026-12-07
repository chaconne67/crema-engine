"""Krema finish check: hold back the answer that ends a tool-using turn and ask the model once
whether work it can do now remains (주인님 2026-11-30; instruction audit finding 12).

A model that used tools may end its turn by reporting a next step instead of taking it. Before the
answer that ends such a turn reaches the user, the engine keeps it off screen and sends the model
one note only the model sees. The user sees one answer, never the held one and then another.

- The turn's first tool round arms the check (``note_tool_round``). From then on each model
  response's text deltas are buffered instead of streamed (``hold_delta``); a response that calls
  tools shows its text as usual (``release_pending`` before its interim delivery).
- The first answer without tool calls is held (``hold_answer``): its row is typed hidden, the note
  goes in as a synthetic user row, the screen is told (status ``finishing``, '마무리 확인 중'), and the
  turn continues.
- The answer after the note decides, also when the model works more with tools first: ``KEEP`` alone
  (marked up, with a full stop, or followed only by the end lines the app strips) sends the held answer out
  as the final; any other answer is the final (``resolve``). The note offers KEEP without excluding tool
  use, so tool rounds keep the answer held (운영 Krema 2026-12-03: dropping it put the word KEEP on screen).
  Once answered, the note stays in the chat as a hidden user row, so the next turn reads the held answer,
  the note and the reply to it in order (운영 점검 2026-12-03: without the note a later turn took its own
  KEEP for words said to the user). A stop while the model answers the note leaves the held answer hidden
  (주인님 2026-12-01).

Once per user turn (state is keyed by ``_current_turn_id``). ``agent.finish_check: false`` in
config turns it off. Not for subagents or the codex app-server runtime (its own turn loop).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from agent.message_metadata import append_message

logger = logging.getLogger("agent.conversation_loop")

FINISH_CHECK_NOTE = (
    "[System note, not shown to the user: the reply above has not been shown yet.] Before it goes out, "
    "compare it with the user's request. If it leaves work you can do now with the tools and permissions you "
    "already have (a next step you announced, a check you skipped, a file you said you would make, a step that "
    "failed one way but another of your tools can do), do that work now instead of reporting it, then write a "
    "new reply. A refusal the system enforces (permission denied, a blocked tool or screen) is not such a step. "
    "Keep the reply only when the request is done, or when what is left needs the user: a step only they can do "
    "(such as signing in), information you cannot find, or a decision their request has not already made (a "
    "request that names the action and its target makes it): anything hard to undo, going out to others or "
    "changing outside systems, deleting what you did not make in this task, or a choice you cannot settle by "
    "looking things up. To keep the reply above as it is, answer with exactly KEEP and nothing else."
)
KEEP = "KEEP"
# KEEP as models write it: marked up or with a full stop; end lines the app strips may follow.
_KEEP_LINE = re.compile(r"[\s>*_`\"'“”‘’]*KEEP[\s*_`\"'“”‘’.!。]*")
_END_LINE = re.compile(r"[ \t>*_`]*(?:CHAT_ROLE:|CHAT_TITLE:|NEXT_INPUT:|\[\[(?:TITLE|ROLE|NEXT_INPUT):)")
FINISHING_STATUS = "finishing"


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
    check = getattr(agent, "_krema_finish_check", None)
    if isinstance(check, _Check) and check.turn_id == (getattr(agent, "_current_turn_id", "") or ""):
        return check
    return None


def _deliver(agent: Any, parts: list[str]) -> None:
    """Held text goes out as one delta: its hundreds of model deltas sent at once overran a watching page's event
    queue (256), and the engine closed that page's stream before the run's end (운영 Krema 2026-12-03 18:06)."""
    text = "".join(parts)
    if text and agent._deliver_to_stream_callbacks(text):
        agent._record_streamed_assistant_text(text)


def note_tool_round(agent: Any) -> None:
    """A response called tools: show its text and arm the check on the turn's first tool round. An answer
    held for the note stays held: after more work the model may still answer KEEP."""
    release_pending(agent)
    if (_check(agent) is None and getattr(agent, "api_mode", "") != "codex_app_server"
            and not getattr(agent, "is_subagent", False) and finish_check_enabled()):
        agent._krema_finish_check = _Check(turn_id=getattr(agent, "_current_turn_id", "") or "")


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
    _show_finishing(agent)
    return True


def _show_finishing(agent: Any) -> None:
    """Tell a watching screen the answer is being checked (status.update kind ``finishing``, shown as
    '마무리 확인 중'): until the check resolves nothing streams, which looks like a stalled turn (주인님
    2026-12-01). No text, so status surfaces that print lines (gateway/run.py) skip it."""
    callback = getattr(agent, "status_callback", None)
    if callable(callback):
        try:
            callback(FINISHING_STATUS, "")
        except Exception:
            logger.debug("finish check: status callback failed", exc_info=True)


def _says_keep(text: Any) -> bool:
    first, _, rest = str(text or "").strip().partition("\n")
    return bool(_KEEP_LINE.fullmatch(first)) and all(not line.strip() or _END_LINE.match(line)
                                                     for line in rest.splitlines())


def resolve(agent: Any, final_msg: dict[str, Any], final_response: Any, messages: list[dict[str, Any]]) -> Any:
    """The answer after the note: KEEP publishes the held answer (the row shows it, the wire keeps the
    model's words); anything else is the new final. The note becomes a lasting hidden row. Returns the
    final response."""
    check = _check(agent)
    if check is None or check.phase != "asked":
        return final_response
    check.phase = "done"
    note = next((row for row in reversed(messages) if row.get("role") == "user"
                 and row.get("content") == FINISH_CHECK_NOTE and row.get("_verification_stop_synthetic")), None)
    if note is not None:
        del note["_verification_stop_synthetic"]
        note["display_kind"] = "hidden"
    held_parts, held_text = check.held_parts, check.held_text
    check.held_parts, check.held_text = [], ""
    if not _says_keep(final_response) or not held_text:
        release_pending(agent)
        return final_response
    check.pending = []
    final_msg.setdefault("api_content", final_msg.get("content"))
    final_msg["content"] = held_text
    _deliver(agent, held_parts)
    return held_text


def is_held_answer(agent: Any, text: Any) -> bool:
    """True while ``text`` is the answer held for the note (a budget exit publishes it)."""
    check = _check(agent)
    return bool(check and check.phase == "asked" and text and text == check.held_text)
