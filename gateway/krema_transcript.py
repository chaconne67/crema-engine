"""The Krema chat screen's view of a session's stored messages (``GET /api/sessions/{id}/messages``).

The screen draws a chat from the engine's record alone. Each row goes through the API server's
compaction projection, then the dashboard's display projection (``_project_for_display``: tool labels,
typed failed turns, the user's own words of a steer, compaction summaries, commentary), the same view the
Hermes desktop reads. The rows keep the ids the screen matches questions and answers by
(``message_uid``, ``platform_message_id``) and their ``display_metadata`` (question id, what the screen
sent with the question, an answer's end lines and how its turn ended).

A ``hidden`` row (an answer the finish check held back, the note only the model sees, a wake) keeps its
place and identity with no content, so pages stay aligned and the screen draws no words for it. A hidden
assistant row also keeps its thinking: the page that ran the turn showed it while the answer was held, and a
reopened chat shows the same work (its '…초 동안 작업함' line).
"""

_KEYS = (
    "id", "session_id", "role", "content", "tool_call_id", "tool_calls", "tool_name", "timestamp",
    "token_count", "finish_reason", "reasoning", "reasoning_content", "display_kind", "display_metadata",
    "platform_message_id", "message_uid", "display_content", "display_commentary", "display_reasoning",
    "tool_call_labels")
_HIDDEN_KEYS = ("id", "session_id", "role", "timestamp", "display_kind", "platform_message_id", "message_uid")
_THINKING_KEYS = ("reasoning", "reasoning_content", "display_reasoning")


def krema_message_rows(rows, *, home, inline_images):
    """Stored wire rows of the profile at ``home`` -> the rows the messages endpoint serves."""
    from gateway.platforms.api_server import _project_client_message
    from hermes_cli.web_routers.sessions import _project_for_display

    projected = _project_for_display([_project_client_message(row) for row in rows], home=home,
                                     inline_images=inline_images)
    return [{key: row[key] for key in _HIDDEN_KEYS + (_THINKING_KEYS if row.get("role") == "assistant" else ())
             if key in row} | {"content": ""}
            if row.get("display_kind") == "hidden" else {key: row[key] for key in _KEYS if key in row}
            for row in projected]
