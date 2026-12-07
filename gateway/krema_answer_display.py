"""What the Krema chat screen shows with a finished turn, kept on the turn's rows in the engine's record.

A run of ``POST /v1/runs`` stores its question as a user row that carries the run id as ``submission_id``
(and the Krema question id, ``gateway/krema_display.py``). When the run ends it merge-patches the
``display_metadata`` of two rows of that turn (other keys stay):

- the question row gets ``krema_end``: how the turn ended, ``{"status": "completed" | "stopped" | "failed" |
  "restarted"}`` with the redacted ``error`` and the ``reason`` when it failed or the gateway shut down. A
  content-policy refusal also keeps Hermes' own ``content_refused`` kind on that row. A turn with no
  ``krema_end`` ended without its run reporting (the engine was killed) or is still running;
- the answer row, the last plain assistant row (no ``display_kind``: not held back by the finish check, not
  Hermes' ``failed_turn`` boundary) with text after the question and before the next question, gets
  ``krema_end_lines`` (the end lines the model wrote: next input, chat title, role; the stored reply leaves
  them out, ``krema_engine.split_end_lines``), ``krema_runtime`` (the provider and model that served the turn),
  ``krema_context`` (the last call's tokens against where the chat is compressed) and ``krema_thoughts`` (the
  Korean of thinking paragraphs translated beside the turn, each with the paragraph it translates as
  ``raw``, so a screen splitting the row's ``reasoning`` on blank lines finds it).

A translation can finish after the turn: it is merged into the answer row then. The screen reads all of this
from the messages endpoint and keeps no copy of its own.
"""
import logging
import threading

from persistence.conversation.messages import TranscriptRead, TranscriptView

logger = logging.getLogger(__name__)
# User rows that belong to a running turn (finish-check note, mid-turn steer, another chat's word drained as a steer).
_INSIDE_TURN = ("hidden", "steer", "peer_message")


def answer_display(result, usage, runtime, run_id=""):
    """The display info a finished run gives its answer row (without translations). The end lines come from the
    result's original reply, or, when the finish check held the turn, from where the hook that took them out kept them."""
    from krema_engine import split_end_lines, take_end_lines

    display = {}
    original = result.get("pre_transform_response")
    kept = take_end_lines(run_id) if run_id else ""
    if end_lines := (split_end_lines(original)[1] if isinstance(original, str) else "") or kept:
        display["krema_end_lines"] = end_lines
    if isinstance(runtime, dict) and runtime.get("model"):
        display["krema_runtime"] = {key: runtime.get(key) or "" for key in ("provider", "model")}
    if isinstance(usage, dict) and usage.get("context_threshold"):
        display["krema_context"] = {"used": usage.get("context_tokens") or 0, "max": usage["context_threshold"]}
    return display


def turn_end(status, *, error="", reason=""):
    """``krema_end`` for the question row from the run's terminal status (``cancelled`` is a stop,
    ``interrupted`` a gateway shutdown)."""
    end = {"status": {"cancelled": "stopped", "interrupted": "restarted"}.get(status, status)}
    if end["status"] in ("failed", "restarted"):
        end |= {key: value for key, value in (("error", error), ("reason", reason)) if value}
    return end


def turn_rows(rows, run_id):
    """``(question, answer)`` wire rows of the run's turn in ``rows`` (oldest first); either may be None."""
    start = next((i for i, row in enumerate(rows) if row.get("role") == "user"
                  and (row.get("display_metadata") or {}).get("submission_id") == run_id), None)
    if start is None:
        return None, None
    answer = None
    for row in rows[start + 1:]:
        if row.get("role") == "user" and row.get("display_kind") not in _INSIDE_TURN:
            break
        if (row.get("role") == "assistant" and not row.get("display_kind")
                and isinstance(row.get("content"), str) and row["content"].strip()):
            answer = row
    return rows[start], answer


class TurnDisplay:
    """One run's turn display. ``thought`` collects translations as they finish; ``record`` finds the turn's
    rows when the run ends and writes everything known; a translation after that is merged at once."""

    def __init__(self, run_id):
        self.run_id = run_id
        self._lock = threading.Lock()
        self._thoughts = []
        self._answer = None  # (store, session_id, row id) once recorded

    def thought(self, raw, text):
        # Writes stay under the lock, so a translation and the end-of-run write never store an older list last.
        with self._lock:
            self._thoughts.append({"raw": raw, "text": text})
            if self._answer is not None:
                _merge(self._answer, {"krema_thoughts": list(self._thoughts)})

    def record(self, store, session_id, end, answer_info):
        """Find the turn in the session's latest page (its compression lineage included) and write."""
        rows = [row.as_wire_row() for row in store.messages.read_transcript(session_id, TranscriptRead(
            view=TranscriptView.DISPLAY, limit=500, latest=True, include_lineage=True))]
        question, answer = turn_rows(rows, self.run_id)
        if question is None:
            logger.info("turn display: no question row for run %s in %s", self.run_id, session_id)
            return
        _merge((store, question["session_id"], question["id"]), {"krema_end": end})
        if answer is None:
            return
        with self._lock:
            self._answer = (store, answer["session_id"], answer["id"])
            patch = answer_info | ({"krema_thoughts": list(self._thoughts)} if self._thoughts else {})
            if patch:
                _merge(self._answer, patch)


def _merge(target, patch):
    store, session_id, row_id = target
    try:
        store.messages.merge_display_metadata(session_id, row_id, patch)
    except Exception:
        logger.warning("turn display: write failed for row %s", row_id, exc_info=True)


async def record_turn_display(adapter, run, turn, end, answer_info):
    """At the end of ``run`` (``gateway/platforms/api_server_runs.py``): write its turn's display info through the
    store the turn wrote to. Without an open store there are no rows to annotate, and none is opened for it: the
    run's end (a stop's cleanup included) waits for this. Never fails the run."""
    import asyncio
    from gateway.platforms.api_server_store import adapter_persistence

    try:
        with adapter._profile_scope(run.request_profile):
            store = adapter_persistence(adapter)
            if store is None:
                return
            session_id = await store.aio.lineage.resolve_resume_target(run.session_id) or run.session_id
        await asyncio.to_thread(turn.record, store, session_id, end, answer_info)
    except Exception:
        logger.warning("turn display: run %s not recorded", run.run_id, exc_info=True)
