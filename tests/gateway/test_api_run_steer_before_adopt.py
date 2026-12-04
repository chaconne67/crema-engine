"""POST /v1/runs/{id}/steer accepted while the claimed turn is still building its agent reaches it."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from agent.interrupt_control import InterruptControlMixin
from gateway.config import GatewayConfig
from gateway.session import SessionStore
from gateway.session_authority import initialize_session_authority
from tests.gateway.fixtures.storage_handles import close_storage_handles, storage_handle
from tests.gateway.test_api_unknown_resolution import _AUTH_HEADERS, _adapter, _runs_client


class Agent(InterruptControlMixin):
    def __init__(self):
        self._pending_steer = None
        self._interrupt_requested = False

    def interrupt(self, *args, **kwargs):
        self._interrupt_requested = True


@pytest.mark.asyncio
async def test_run_steer_before_adoption_reaches_the_turns_agent_not_the_cached_one(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    store = SessionStore(tmp_path / "sessions", GatewayConfig())
    db = storage_handle(tmp_path)
    stale, fresh = Agent(), Agent()
    claimed, steered = asyncio.Event(), threading.Event()
    seen = {}

    async def answer(event):
        from gateway.session_results import execution_result
        authority = runner.session_authority
        sid = next(iter(authority.sessions))
        claimed.set()
        await asyncio.to_thread(steered.wait, 5)
        # The turn builds a fresh agent (the cached one is replaced) and the wiring adopts it.
        generation = authority._handle(SimpleNamespace(profile_id=authority.profile_id, session_id=sid)).execution_generation
        await asyncio.to_thread(authority.adopt_agent, sid, generation, fresh)
        seen["drained"] = fresh._drain_pending_steer()
        execution_result.get()["result"] = {"final_response": "ok", "messages": []}
        return "ok"

    # The previous turn's reusable agent is what the route resolves to before adoption.
    runner = SimpleNamespace(session_store=store, _draining=False, _handle_message=answer,
                             _cached_agent_for=lambda route: stale, persistence=db)
    authority = await initialize_session_authority(runner, profile_id="default", instance_id="api-steer")
    adapter = _adapter(runner, db)
    runner._adapter_for_source = lambda source: adapter
    client = _runs_client(adapter)
    await client.start_server()
    try:
        started = await client.post("/v1/runs", json={"input": "build it", "session_id": "api-session"},
                                    headers=_AUTH_HEADERS | {"Idempotency-Key": "steer-run"})
        assert started.status == 202, await started.text()
        run_id = (await started.json())["run_id"]
        await asyncio.wait_for(claimed.wait(), 5)

        for text in ("use the staging db", "and skip tests"):
            response = await client.post(f"/v1/runs/{run_id}/steer", json={"input": text}, headers=_AUTH_HEADERS)
            assert response.status == 200, await response.text()
            assert (await response.json())["accepted"] is True
        steered.set()
        await asyncio.wait_for(authority.sessions["api-session"].task, 5)

        assert seen["drained"] == "use the staging db\nand skip tests", "the acknowledged steer was lost"
        assert stale._pending_steer is None, "the replaced cached agent must not swallow it"
        assert not authority.pending_steers
    finally:
        steered.set()
        for task in list(adapter._active_run_tasks.values()):
            task.cancel()
        await client.close()
        adapter._response_store.close()
        adapter._run_idempotency_store.close()
        db.close()
        store.close_all_db_handles()


@pytest.mark.asyncio
async def test_chat_input_receipt_and_status_during_scheduled_run(tmp_path, monkeypatch):
    from gateway.session_results import execution_result
    from tests.gateway.test_api_unknown_resolution import _OTHER_AUTH_HEADERS

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    store = SessionStore(tmp_path / "sessions", GatewayConfig())
    db = storage_handle(tmp_path)
    started, finish = asyncio.Event(), asyncio.Event()
    executed = []

    async def answer(event):
        executed.append(event.text)
        if len(executed) == 1:
            started.set()
            await finish.wait()
        result = {"final_response": "결과를 확인했습니다.", "messages": []}
        execution_result.get()["result"] = result
        return result["final_response"]

    runner = SimpleNamespace(session_store=store, _draining=False, _handle_message=answer, persistence=db)
    await initialize_session_authority(runner, profile_id="default", instance_id="chat-intake")
    adapter = _adapter(runner, db)
    runner._adapter_for_source = lambda source: adapter
    client = _runs_client(adapter)
    await client.start_server()
    session = "agent-client-receipt"

    async def post(key, body, headers=_AUTH_HEADERS):
        response = await client.post("/v1/runs", headers={**headers, "Idempotency-Key": "krema-input:" + key},
                                     json={"session_id": session, **body})
        return response.status, await response.json()

    try:
        code, first = await post("schedule", {"input": "이미지 확인"})
        assert code == 202, first
        await asyncio.wait_for(started.wait(), 5)
        adapter._set_run_status(first["run_id"], "running", scheduled=True)
        commit = {"input": "커밋", "krema_intake": {"label": "커밋"}}
        code, receipt = await post("commit", commit)
        assert code == 202 and receipt["receipt"]["queued"], receipt
        assert "이미지 확인" in receipt["receipt"]["message"] and "커밋" in receipt["receipt"]["message"]
        _, duplicate = await post("commit", commit)
        assert duplicate["replayed"] and duplicate["run_id"] == receipt["run_id"]
        status = {"krema_intake": {"subject": "커밋"}}
        code, reply = await post("ask", status)
        assert code == 200 and "대기 중" in reply["message"]
        _, other = await post("ask-other", status, _OTHER_AUTH_HEADERS)
        assert "찾지 못" in other["message"]
        _, other_chat = await post("ask-chat", {**status, "session_id": "agent-client-other"})
        assert "찾지 못" in other_chat["message"]
        assert executed == ["이미지 확인"]
        finish.set()
        await asyncio.wait_for(asyncio.gather(*list(adapter._active_run_tasks.values())), 8)
        _, done = await post("ask-again", status)
        assert "결과를 확인했습니다." in done["message"]
        assert executed == ["이미지 확인", "커밋"]
    finally:
        finish.set()
        await client.close()
        adapter._response_store.close()
        adapter._run_idempotency_store.close()
        db.close()
        store.close_all_db_handles()
