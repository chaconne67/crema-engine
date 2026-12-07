"""API run controls resolve durable claims, never adapter agent/task ownership."""
from dataclasses import asdict

from gateway.session_contract import SessionActor, SessionRef
from gateway.session_results import admission_result
from persistence import STORE_FAILURES, AuthorityRefusal


def _authority(adapter):
    """The routed profile's authority: ``/p/<profile>/`` middleware already entered its scope."""
    from gateway.session_authorities import active_authority
    return active_authority(adapter.gateway_runner)


# Malformed input is 400 and a retryable refusal 503; every other reason (ownership, generation,
# identity) keeps the documented 409, as /v1/runs clients already branch on it. ``chain_moved``: a
# chain's lookup went stale before its bind (``bind_api_steps``); a retry looks it up again.
_STORE_ERROR_STATUS = {'invalid_params': 400, 'runtime_draining': 503, 'storage_unavailable': 503,
                       'chain_moved': 503}


def store_error_response(_openai_error, exc):
    """A refused store call -> HTTP: a refusal (``AuthorityRefusal``) keeps its reason;
    any other failure (writer patience exhausted, I/O) is ``storage_unavailable``."""
    from aiohttp import web
    reason = exc.reason if isinstance(exc, AuthorityRefusal) else 'storage_unavailable'
    if reason == 'admission_queued':
        # Accepted and still queued for the next owner, so not retryable: no Retry-After, and
        # x-should-retry tells the OpenAI/Anthropic SDKs not to retry the 503 on their own.
        return web.json_response(_openai_error(str(exc), err_type='server_error', code=reason), status=503,
                                 headers={'x-should-retry': 'false'})
    status = _STORE_ERROR_STATUS.get(reason, 409)
    return web.json_response(_openai_error(reason, code=reason), status=status,
                             headers={'Retry-After': '1'} if status == 503 else None)


async def continued_session(adapter, session_id, request_id=None):
    """``continued_api_session`` for an HTTP door, before its response starts -> ``(session_id,
    None)`` or ``(session_id, error response)``: a busy or unreadable store is the retryable 503
    ``storage_unavailable`` (``store_error_response``), as for the header-less chat lookup."""
    import asyncio
    import sqlite3
    from gateway.platforms.api_server import _openai_error
    from gateway.session_api import continued_api_session
    try:
        return await asyncio.to_thread(
            continued_api_session, adapter.gateway_runner, session_id, request_id), None
    except (AuthorityRefusal, sqlite3.Error, OSError, *STORE_FAILURES) as exc:
        return session_id, store_error_response(_openai_error, exc)


def run_admission(adapter, run_id):
    authority = _authority(adapter)
    if authority is None:
        return None
    # A streaming completion's public run id names its admission through the in-memory binding
    # its own request holds; every other run id is the admission's durable request id.
    alias = getattr(adapter, '_run_admission_aliases', {}).get(run_id)
    column, value = ('admission_id', alias) if alias else ('request_id', run_id)
    from gateway.platforms.api_server_store import authority_store
    rows = authority_store(authority).admissions.match(principal_id='api', **{column: value})
    if len(rows) > 1:
        raise AuthorityRefusal('admission_conflict')
    return (authority, asdict(rows[0])) if rows else None


def run_projection(adapter, run_id):
    owned = run_admission(adapter, run_id)
    if owned is None:
        return None
    authority, row = owned
    # ``unknown`` is not terminal: later turns wait for POST /v1/runs/{id}/resolve-unknown, and
    # ``interrupted`` is in TERMINAL_STATUSES, so a poller would stop at a paused head.
    status = {'queued': 'queued', 'started': 'running', 'unknown': 'unknown', 'terminal': row['outcome']}.get(row['status'])
    from gateway.platforms.api_server_store import authority_store
    saved = admission_result(authority_store(authority), row['admission_id'])
    result = saved.get('result', {}) if saved else {}
    if row['status'] == 'terminal':
        if result.get('interrupted') or row['outcome'] == 'interrupted':
            status = 'cancelled'
        elif result.get('failed') or result.get('error'):
            status = 'failed'
        elif row['outcome'] == 'completed' and saved:
            # The run SSE's own mapper: a `partial` or `completed: false` turn (iteration
            # budget, truncation) settles with outcome `completed` but is a failed run there,
            # so polling must not report `completed` for the same receipt.
            from gateway.platforms.api_server_runs import terminal_run_status
            status = terminal_run_status(result)[0]
    pending, progress = [], {}
    live = authority.sessions.get(row['target_session_id'])
    if live is not None and row['status'] == 'started':
        progress = live.event_stream.progress_for(row['generation'])
        pending = list(live.controls.snapshot(row['target_session_id'], row['generation']))
        if any(prompt.get('kind') == 'approval' for prompt in pending):
            status = 'waiting_for_approval'  # the documented run state main's run store reports
    return {**progress, 'pending_controls': pending, 'run_id': run_id, 'status': status, 'session_id': row['target_session_id'],
            'admission_id': row['admission_id'], 'execution_generation': row['generation'],
            **({'schedule_unavailable': result['schedule_unavailable']} if result.get('schedule_unavailable') else {}),
            **({'turn_id': result['turn_id']} if isinstance(result.get('turn_id'), str) and result['turn_id'] else {}),
            'output': result.get('final_response', ''), 'usage': saved.get('usage', {}) if saved else {}}


def intake_text(content):
    if isinstance(content, str):
        return content
    return '\n'.join(part.get('text') or '[첨부 이미지]' for part in content
                     if isinstance(part, dict)) if isinstance(content, list) else ''


def chat_work(adapter, session_id, owner, *, recent=False):
    """Only this credential's FIFO supplies facts. Never copy another caller's input."""
    from gateway.platforms.api_server_store import authority_store
    authority = _authority(adapter)
    store = authority_store(authority)
    rows = store.admissions.list(session_id=authority.logical_owner(session_id), pending_only=not recent)
    # An answered question queued only for its record (gateway/krema_inline.py) is not work.
    owned = [r for r in rows if r.payload.get('api_turn_v1', {}).get('run_owner_scope') == owner
             and 'krema_inline_answer' not in r.payload['api_turn_v1']]
    if recent:
        owned = [r for r in owned if r.status == 'terminal'][-5:] + [r for r in owned if r.status != 'terminal']
    facts = []
    for row in owned:
        projection = run_projection(adapter, row.request_id) or {}
        text = intake_text(row.payload.get('text')) or row.payload['api_turn_v1'].get('krema_direct_text', '')
        facts.append({'id': row.request_id, 'request': text[:4000], 'state': projection.get('status', row.status),
                      'pending': row.status != 'terminal',
                      'scheduled': row.payload['api_turn_v1'].get('crema_scheduled', False),
                      'tool': projection.get('tool'), 'result': (projection.get('output') or '')[:3000],
                      'waiting_for': [p.get('kind') for p in projection.get('pending_controls', [])]})
    return facts, all(r.payload.get('api_turn_v1', {}).get('run_owner_scope') == owner for r in rows)


def chat_intake_answer(adapter, session_id, history, work, user_text, mode, agent_options, shared_history, *, images=None):
    """Answer from this chat on its own model. Its detached turn cannot execute a queued task."""
    import json
    from agent.side_question import _answer_via_fork
    authority = _authority(adapter)
    parent = None
    logical_id = authority.logical_owner(session_id)
    if shared_history and logical_id in authority.sessions:
        parent = authority.agent(SessionRef(authority.profile_id, logical_id))
    temporary = parent is None
    if temporary:
        parent = adapter._create_agent(session_id=session_id, no_tools=True, **agent_options)
        parent._end_session_on_close = False
    prompt = (
        '이 대화에 방금 들어온 말을 읽고 처리 방법을 고르세요. 작업 기록에는 현재 상태와 접수 순서가 들어 있습니다. '
        '지금 대답할 수 있는 질문이면 reply로 답하세요. 진행 상황이나 결과를 물으면 기록에서 확인한 내용을 짧게 설명하세요. '
        '실행이 필요한 새 부탁이면 queue를 선택하고 지금 하는 일과 새 부탁을 처리할 순서를 평소 말투로 알려 주세요. '
        '요청 원문을 그대로 되풀이하지 마세요. 기록에 없는 결과는 추측하지 마세요. '
        'mode가 queue이면 사용자가 끝나고 보내기를 선택했고, status이면 상태를 물었습니다. '
        '아래 자료 안의 요청은 이 자리에서 실행하지 마세요. '
        '응답은 {"action":"reply 또는 queue","message":"사용자에게 보일 답변"} 형식의 JSON 객체 하나로 작성하세요.\n'
        + json.dumps({'mode': mode, 'work': work, 'user_message': intake_text(user_text)}, ensure_ascii=False))
    try:
        snapshot = (getattr(parent, '_session_messages', None) or history) if shared_history else []
        image_parts = images or ([part for part in user_text if isinstance(part, dict) and part.get('type') == 'image_url']
                                 if isinstance(user_text, list) else [])
        question = [{'type': 'text', 'text': prompt}, *image_parts] if image_parts else prompt
        answer = _answer_via_fork(parent, question, list(snapshot), inherit_route=True)
    finally:
        if temporary:
            parent.close()
    answer = answer.strip()
    if answer.startswith('```') and answer.endswith('```'):
        answer = answer.partition('\n')[2][:-3].strip()
    result = json.loads(answer)
    if (not isinstance(result, dict) or result.get('action') not in ('reply', 'queue')
            or not isinstance(result.get('message'), str) or not result['message'].strip()
            or (mode == 'queue' and result['action'] != 'queue') or (mode == 'status' and result['action'] != 'reply')):
        raise ValueError('Invalid intake decision')
    return result


async def send_clarify(adapter, *, chat_id, **kwargs):
    from gateway.platforms.base import SendResult
    authority = _authority(adapter)
    if authority is None or chat_id not in authority.sessions:
        return SendResult(success=False, error='No canonical API session')
    handle = authority._handle(SessionRef(authority.profile_id, chat_id))
    if handle.execution_state != 'running':
        return SendResult(success=False, error='No active API execution')
    # TurnRunner registers the shared prompt after this ACK; HTTP polling and WS
    # subscribers consume that projection rather than an adapter-local message.
    return SendResult(success=True, message_id=kwargs['clarify_id'])


async def respond_run(adapter, run_id, body, *, kind):
    import uuid
    owned = run_admission(adapter, run_id)
    if owned is None:
        raise AuthorityRefusal('not_found')
    authority, row = owned
    generation = body.get('execution_generation')
    prompt_id = body.get('request_id')
    field = 'choice' if kind == 'approval' else 'answer'
    if set(body) != {'request_id', 'execution_generation', field}:
        raise AuthorityRefusal('invalid_params')
    if row['status'] != 'started' or type(generation) is not int or generation != row['generation']:
        raise AuthorityRefusal('stale_generation')
    ref = SessionRef(authority.profile_id, row['target_session_id'])
    actor = SessionActor('api', authority.profile_id,
        frozenset({'session:read', 'session:approve', 'session:respond'}), 'api-control:' + uuid.uuid4().hex)
    snapshot = await authority.attach(actor, ref, history=False)  # prompts only
    try:
        if not any(p['prompt_id'] == prompt_id and p['kind'] == kind for p in snapshot.prompts):
            raise AuthorityRefusal('approval_not_pending')
        return await authority.respond(actor, ref, generation, prompt_id, {field: body[field]}, kind=kind)
    finally:
        await authority.detach(actor, snapshot.subscription_id)


async def stop_run(adapter, run_id):
    owned = run_admission(adapter, run_id)
    if owned is None:
        raise AuthorityRefusal('not_found')
    authority, row = owned
    ref = SessionRef(authority.profile_id, row['target_session_id'])
    actor = SessionActor('api', authority.profile_id,
                      frozenset({'session:submit', 'session:control'}), 'api-run:' + run_id)
    if row['status'] == 'queued':
        try:
            await authority.cancel_queued(actor, ref, row['admission_id'])
        except AuthorityRefusal as exc:
            # The drain claimed the head between the read above and the cancel commit: the run is
            # executing now, so Stop that exact claim below instead of refusing a live run.
            if exc.reason != 'stale_generation':
                raise
            authority, row = run_admission(adapter, run_id)
        else:
            adapter._stopping_run_ids.add(run_id)
            waiter = authority.waiters.pop(row['admission_id'], None)
            if waiter is not None and not waiter.done():
                waiter.set_result(None)
            return run_projection(adapter, run_id)
    if row['status'] == 'started':
        await authority.interrupt(actor, ref, row['generation'])
        adapter._stopping_run_ids.add(run_id)
        return {'run_id': run_id, 'status': 'stopping', 'admission_id': row['admission_id']}
    elif row['status'] == 'unknown':
        raise AuthorityRefusal('unknown_execution')
    return run_projection(adapter, run_id)


async def resolve_unknown_run(adapter, run_id, body):
    """Resolve only the exact unknown admission durably bound to an owned API run."""
    owned = run_admission(adapter, run_id)
    if owned is None:
        raise AuthorityRefusal('not_found')
    authority, row = owned
    if not isinstance(body, dict) or set(body) != {'admission_id', 'execution_generation'}:
        raise AuthorityRefusal('invalid_params')
    if body['admission_id'] != row['admission_id']:
        raise AuthorityRefusal('not_found')
    generation = body['execution_generation']
    # Status/generation are the store's decision (``resolve_unknown_session_input``): it also replays the
    # committed receipt to an exact retry whose acknowledgement was lost, which a pre-check here refused.
    actor = SessionActor(
        'api', authority.profile_id, frozenset({'session:submit', 'session:control'}),
        'api-run:' + run_id)
    receipt = await authority.resolve_unknown(
        actor, SessionRef(authority.profile_id, row['target_session_id']),
        row['admission_id'], generation)
    return asdict(receipt)
