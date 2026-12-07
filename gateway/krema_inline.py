"""Krema: a short question the chat answered beside its turns is kept in the engine's record.

When a chat has work in progress, a new input first goes to the chat's own model (``krema_intake``,
``gateway/platforms/api_server_authority_runs.py``). A question it can answer at once (``reply``) gets its
answer back right away, and the answer is not a turn. The question and the answer are still the chat's: the
next turn's model reads them, and the screen draws them from the engine's record.

They are admitted to the session's FIFO like any input (``api_turn_v1.krema_inline_answer`` carries the answer),
so they land after the turn that was running and the inputs sent before them, never inside another turn's rows.
When the admission comes up, its two rows are written once, keyed by the run id (the question row's
``submission_id``), and it settles without a model call, as a completion note does
(``gateway/session_completion_notes.py``). The question row also carries the Krema question id, what the screen
sent with it (``krema_display``) and ``krema_end`` ``completed`` (``gateway/krema_answer_display.py``).
"""
import logging
from functools import partial

logger = logging.getLogger(__name__)


async def admit_inline_answer(adapter, request_profile, answer, **admission):
    """Queue the answered question (``admit_api_turn_async`` keyword arguments; its text only, an image as
    ``[첨부 이미지]``: the screen's ``krema_display`` names the attachments) for its record. The answer is already
    the user's: a failure here is logged, never returned to the screen."""
    from gateway.session_api_turn import admit_api_turn_async
    try:
        with adapter._profile_scope(request_profile):
            authority, ref, row = await admit_api_turn_async(adapter, krema_inline_answer=answer, **admission)
        if row['status'] == 'queued':
            authority._schedule(ref)
    except Exception:
        logger.warning("inline answer: run %s not queued for the record", admission.get('active_run_id'), exc_info=True)


async def record_inline_answer(authority, ref, row):
    """The claimed *row*'s response when it is an answered question (written, settled without a model call),
    else None."""
    data = row['payload'].get('api_turn_v1') or {}
    answer = data.get('krema_inline_answer')
    if answer is None:
        return None
    from gateway.session_persistence import authority_persistence
    from gateway.session_runtime_workers import tracked_write
    from gateway.session_viewer_close import _physical_target
    metadata = {key: data[key] for key in ('krema_input_id', 'krema_display') if data.get(key)}
    target = _physical_target(authority, ref.session_id)
    await tracked_write(authority, partial(
        authority_persistence(authority).messages.append_answered_question, target, row['request_id'],
        row['payload']['text'], answer, {**metadata, 'krema_end': {'status': 'completed'}}))
    live = authority.sessions.get(ref.session_id)
    refresh = getattr(authority.runner, '_refresh_agent_cache_message_count', None)
    if refresh is not None and live is not None:  # the owner's own rows: a cached agent stays, as after a turn
        await refresh(live.route, target)
    authority.pending_results[row['admission_id']] = {'result': {'final_response': '', 'messages': []}, 'usage': {}}
    return ''
