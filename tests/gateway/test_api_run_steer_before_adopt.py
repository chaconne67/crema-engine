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


@pytest.mark.parametrize("subject_mode", [False, True])
@pytest.mark.asyncio
async def test_chat_input_receipt_and_status_during_scheduled_run(tmp_path, monkeypatch, subject_mode):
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
        result = {"final_response": "결과를 확인했습니다.", "messages": [], "turn_id": "turn-result"}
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

    from agent import side_question
    import json
    calls = []
    resident = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(adapter, "_create_agent", lambda **kwargs: resident)
    runner._resident_agent_for = lambda key: resident

    def model(parent, prompt, history, *, inherit_route):
        assert parent is resident and inherit_route
        if isinstance(prompt, list):
            assert prompt[-1]["type"] == "image_url"
            assert prompt[-1]["image_url"]["url"].startswith("data:image/")
            prompt = prompt[0]["text"]
        data = json.loads(prompt.splitlines()[-1])
        calls.append(data)
        text = data["user_message"]
        if text == "모델 오류 시험":
            return "bad output"
        if text == "커밋" and data["mode"] != "status":
            assert data["work"][0]["request"] == "이미지 확인"
            assert data["work"][0]["state"] == "running"
            return json.dumps({"action": "queue", "message": "사진을 확인한 뒤 변경 사항을 기록할게요."})
        return json.dumps({"action": "reply", "message": "앞선 확인이 끝나기를 기다려요." if
                           data["work"][-1]["state"] == "queued" else data["work"][-1]["result"]})

    monkeypatch.setattr(side_question, "_answer_via_fork", model)
    try:
        code, first = await post("schedule", {"input": "이미지 확인", "krema_intake": {"mode": "auto"}})
        assert code == 202 and "receipt" not in first and not calls
        recovered = await client.get("/v1/krema-inputs/schedule", params={"session_id": session},
                                     headers=_AUTH_HEADERS)
        recovered_body = await recovered.json()
        assert recovered.status == 200
        assert recovered_body["run_id"] == first["run_id"]
        assert recovered_body["status"] == "queued"
        assert (await client.get("/v1/krema-inputs/schedule", params={"session_id": "agent-client-other"},
                                 headers=_AUTH_HEADERS)).status == 404
        assert (await client.get("/v1/krema-inputs/schedule", params={"session_id": session},
                                 headers=_OTHER_AUTH_HEADERS)).status == 404
        await asyncio.wait_for(started.wait(), 5)
        adapter._set_run_status(first["run_id"], "running", scheduled=True)
        commit = {"input": "커밋", "krema_intake": {"mode": "auto"}}
        left, right = await asyncio.gather(post("commit", commit), post("commit", commit))
        assert left[0] == right[0] == 202
        assert left[1]["receipt"] == right[1]["receipt"] == {"queued": True, "message": "사진을 확인한 뒤 변경 사항을 기록할게요."}
        assert left[1]["run_id"] == right[1]["run_id"] and len(calls) == 1
        if subject_mode:
            status_key = "ask-subject"
            status = {"input": "THIS INPUT MUST NOT BE SENT", "krema_intake": {
                "subject": "이 사진에서 진행 중인 작업을 설명해 주세요.",
                "images": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,BB=="}}],
            }}
            expected_text = "이 사진에서 진행 중인 작업을 설명해 주세요."
        else:
            status_key = "ask"
            status = {"input": [{"role": "user", "content": [
                {"type": "text", "text": "아까 말한 변경 사항은 어찌 되어 가요?"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            ]}], "krema_intake": {"mode": "auto"}}
            expected_text = "아까 말한 변경 사항은 어찌 되어 가요?\n[첨부 이미지]"
        code, reply = await post(status_key, status)
        assert code == 200 and reply == {"message": "앞선 확인이 끝나기를 기다려요."}
        assert calls[-1]["user_message"] == expected_text
        assert await post(status_key, status) == (200, reply) and len(calls) == 2
        recovered_inline = await client.get(f"/v1/krema-inputs/{status_key}", params={"session_id": session},
                                            headers=_AUTH_HEADERS)
        # Still answered while its record waits behind the running turn (gateway/chats/restore.py reads this).
        assert {key: (await recovered_inline.json())[key] for key in ("status", "krema_inline")} == {
            "status": "completed", "krema_inline": reply["message"]}
        assert (await post(status_key, commit))[0] == 409
        legacy = {"krema_intake": {"subject": "커밋"}}
        assert (await post("ask-other", legacy, _OTHER_AUTH_HEADERS))[0] == 404
        assert (await post("ask-chat", {**legacy, "session_id": "agent-client-other"}))[0] == 404
        assert len(calls) == 2 and executed == ["이미지 확인"]
        assert (await post("bad", {**commit, "input": "모델 오류 시험"}))[0] == 503
        finish.set()
        await asyncio.wait_for(asyncio.gather(*list(adapter._active_run_tasks.values())), 8)
        _, done = await post("ask-again", legacy)
        assert done == {"message": "결과를 확인했습니다."}
        assert await post(status_key, status) == (200, reply)
        assert executed == ["이미지 확인", "커밋"]
        recovered_done = await client.get("/v1/krema-inputs/schedule", params={"session_id": session},
                                          headers=_AUTH_HEADERS)
        recovered_done_body = await recovered_done.json()
        assert recovered_done_body["output"] == "결과를 확인했습니다."
        assert recovered_done_body["turn_id"] == "turn-result"
        # Each answered question is in the chat's record once, after the turns sent before it (gateway/krema_inline.py).
        for _ in range(100):
            rows = db.messages.read_transcript(session)
            if len(rows) >= 4:
                break
            await asyncio.sleep(0.05)
        assert [(row.role, row.content) for row in rows] == [
            ("user", expected_text), ("assistant", "앞선 확인이 끝나기를 기다려요."),
            ("user", "커밋"), ("assistant", "결과를 확인했습니다.")]
        assert {key: rows[0].display_metadata[key] for key in ("krema_input_id", "krema_end")} == {
            "krema_input_id": status_key, "krema_end": {"status": "completed"}}
        assert rows[0].display_metadata["submission_id"].startswith("run_")
        assert executed == ["이미지 확인", "커밋"]
    finally:
        finish.set()
        await client.close()
        adapter._response_store.close()
        adapter._run_idempotency_store.close()
        db.close()
        store.close_all_db_handles()
