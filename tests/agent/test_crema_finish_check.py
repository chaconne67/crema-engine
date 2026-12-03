"""Krema finish check (``agent/crema_finish_check.py``; instruction audit finding 12).

After a tool round, the answer that would end the turn is held off screen and the model gets one note
only it sees. The user sees one answer: the held one (the model answered KEEP), or the one written
after more work. Driven through the real agent loop against a loopback model; no real model API.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent.crema_finish_check import FINISH_CHECK_NOTE, note_tool_round, release_pending
from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall, write_hermes_home

pytestmark = pytest.mark.real_finish_check

ANSWER = "I found the port setting in config.yaml. Next I will change it to 8080."
DONE = "Changed the port setting in config.yaml to 8080."
COMMENTARY = "Checking the task list first."
_CONFIG = (
    "updates:\n  check: false\n"
    "models_dev:\n  url: http://127.0.0.1:9/api.json\n"
    "skills:\n  creation_nudge_interval: 0\nmemory:\n  nudge_interval: 0\n"
    'tools:\n  tool_search:\n    enabled: "off"\n'
    "platform_toolsets:\n  api_server: [todo]\n"
)


def _home(base_url, *, enabled=True):
    home = write_hermes_home(Path(os.environ["HERMES_HOME"]), base_url, extra_config=_CONFIG)
    if not enabled:
        config = home / "config.yaml"
        config.write_text(config.read_text(encoding="utf-8").replace("agent:\n", "agent:\n  finish_check: false\n", 1),
                          encoding="utf-8")
    return home


def _run(script, *, enabled=True, statuses=None):
    from run_agent import AIAgent

    with FakeLLMServer(script) as srv:
        _home(srv.base_url, enabled=enabled)
        agent = AIAgent(base_url=srv.base_url, api_key="sk-fake-e2e", provider="custom", model="fake-model",
                        quiet_mode=True, skip_context_files=True, skip_memory=True, enabled_toolsets=["todo"])
        deltas: list = []
        interims: list = []
        agent.stream_delta_callback = deltas.append
        agent.interim_assistant_callback = lambda text, **_: interims.append(text)
        if statuses is not None:
            agent.status_callback = lambda kind, text=None: statuses.append((kind, text))
        result = agent.run_conversation("change the port to 8080")
        requests = srv.main_requests()
    return result, "".join(d for d in deltas if d), interims, requests


def _notes(request):
    return [m for m in request["messages"] if m.get("role") == "user" and m.get("content") == FINISH_CHECK_NOTE]


def test_keep_shows_the_held_answer_once():
    result, shown, interims, requests = _run([ToolCall("todo_list", {}), Text(ANSWER), Text("KEEP")])

    assert result["final_response"] == ANSWER
    assert len(requests) == 3 and len(_notes(requests[2])) == 1
    assert shown.strip() == ANSWER and "KEEP" not in shown and not interims
    rows = [m for m in result["messages"] if m.get("role") == "assistant" and not m.get("tool_calls")]
    # The held row stays hidden; the KEEP row shows the held answer and keeps KEEP for the model.
    assert rows[0]["content"] == ANSWER and rows[0]["display_kind"] == "hidden"
    assert rows[1]["content"] == ANSWER and rows[1]["api_content"] == "KEEP" and not rows[1].get("display_kind")
    # The note stays as a hidden user row: the next turn reads the held answer, the note and KEEP in order
    # (운영 점검 2026-12-03: without it a later turn took its own KEEP for words said to the user).
    notes = [m for m in result["messages"] if m.get("content") == FINISH_CHECK_NOTE]
    assert len(notes) == 1 and notes[0]["role"] == "user" and notes[0]["display_kind"] == "hidden"
    assert not any(key.endswith("_synthetic") for key in notes[0])


def test_the_screen_is_told_once_while_the_answer_is_held():
    """'마무리 확인 중' on the work line: nothing streams until the check resolves (주인님 2026-12-01)."""
    from agent.crema_finish_check import FINISHING_STATUS

    statuses: list = []
    _run([ToolCall("todo_list", {}), Text(ANSWER), Text("KEEP")], statuses=statuses)
    assert [s for s in statuses if s[0] == FINISHING_STATUS] == [(FINISHING_STATUS, "")]

    statuses.clear()
    _run([Text(DONE)], statuses=statuses)
    assert all(kind != FINISHING_STATUS for kind, _ in statuses)


def test_more_work_drops_the_held_answer():
    result, shown, interims, requests = _run(
        [ToolCall("todo_list", {}), Text(ANSWER), ToolCall("todo_list", {}), Text(DONE)])

    assert result["final_response"] == DONE
    assert len(requests) == 4 and len(_notes(requests[3])) == 1  # once per turn
    assert ANSWER not in shown and ANSWER not in interims and shown.strip() == DONE


def test_keep_after_more_work_shows_the_held_answer():
    """After the note the model checks more with tools, then keeps the held answer: the screen gets that
    answer once, never the word KEEP (운영 Krema 2026-12-03 12:56)."""
    result, shown, interims, requests = _run(
        [ToolCall("todo_list", {}), Text(ANSWER), ToolCall("todo_list", {}), Text("KEEP")])

    assert result["final_response"] == ANSWER
    assert len(requests) == 4 and len(_notes(requests[3])) == 1
    assert shown.strip() == ANSWER and "KEEP" not in shown + "".join(interims)
    rows = [m for m in result["messages"] if m.get("role") == "assistant" and not m.get("tool_calls")]
    assert rows[0]["content"] == ANSWER and rows[0]["display_kind"] == "hidden"
    assert rows[-1]["content"] == ANSWER and rows[-1]["api_content"] == "KEEP" and not rows[-1].get("display_kind")


def test_a_new_answer_replaces_the_held_one():
    result, shown, interims, requests = _run([ToolCall("todo_list", {}), Text(ANSWER), Text(DONE)])

    assert result["final_response"] == DONE
    assert len(requests) == 3
    assert ANSWER not in shown and ANSWER not in interims and shown.strip() == DONE


def test_tool_call_text_still_shows_before_the_tools_run():
    result, shown, interims, _ = _run([ToolCall("todo_list", {}, text=COMMENTARY), Text(ANSWER), Text("KEEP")])

    assert result["final_response"] == ANSWER
    assert COMMENTARY in shown + "".join(interims)
    assert shown.count(ANSWER) == 1


def test_a_turn_without_tools_is_not_checked():
    result, shown, _, requests = _run([Text(ANSWER)])

    assert result["final_response"] == ANSWER and len(requests) == 1 and shown.strip() == ANSWER


def test_config_turns_it_off():
    result, shown, _, requests = _run([ToolCall("todo_list", {}), Text(ANSWER)], enabled=False)

    assert result["final_response"] == ANSWER and len(requests) == 2 and shown.strip() == ANSWER


def _armed_agent(api_mode, deltas):
    from run_agent import AIAgent

    agent = AIAgent(api_key="test-key", base_url="https://openrouter.ai/api/v1", model="test/model",
                    quiet_mode=True, skip_context_files=True, skip_memory=True,
                    stream_delta_callback=deltas.append)
    agent.api_mode = api_mode
    agent._interrupt_requested = False
    agent._current_turn_id = "turn-1"
    note_tool_round(agent)  # the turn's first tool round arms the check
    return agent


def test_codex_responses_stream_is_held_until_released():
    deltas: list = []
    agent = _armed_agent("codex_responses", deltas)
    events = [
        SimpleNamespace(type="response.created"),
        SimpleNamespace(type="response.output_text.delta", delta=ANSWER),
        SimpleNamespace(type="response.completed", response=SimpleNamespace(status="completed", id="r1", usage=None)),
    ]

    class _Stream:
        def __iter__(self):
            return iter(events)

        def close(self):
            return None

    client = MagicMock()
    client.responses.create.return_value = _Stream()
    agent._run_codex_stream({}, client=client)
    assert deltas == []
    release_pending(agent)
    assert "".join(deltas) == ANSWER


def test_held_text_goes_out_in_one_delta():
    # 운영 Krema 2026-12-03 18:06: a held answer sent as its hundreds of model deltas at once overran the page's event
    # queue (256), and the engine closed the page's stream before the run's end.
    deltas: list = []
    agent = _armed_agent("codex_responses", deltas)
    answer = ANSWER * 20
    events = [SimpleNamespace(type="response.created"),
              *(SimpleNamespace(type="response.output_text.delta", delta=part) for part in answer),
              SimpleNamespace(type="response.completed", response=SimpleNamespace(status="completed", id="r1", usage=None))]

    class _Stream:
        def __iter__(self):
            return iter(events)

        def close(self):
            return None

    client = MagicMock()
    client.responses.create.return_value = _Stream()
    agent._run_codex_stream({}, client=client)
    assert deltas == []
    release_pending(agent)
    assert deltas == [answer]


def test_anthropic_stream_is_held_until_released():
    deltas: list = []
    agent = _armed_agent("anthropic_messages", deltas)
    events = [SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=ANSWER)),
              SimpleNamespace(type="message_stop")]
    stream = MagicMock()
    stream.__enter__ = MagicMock(return_value=stream)
    stream.__exit__ = MagicMock(return_value=False)
    stream.__iter__ = MagicMock(return_value=iter(events))
    stream.get_final_message.return_value = SimpleNamespace(content=[], stop_reason="end_turn")
    agent._anthropic_client = MagicMock()
    agent._anthropic_client.messages.stream.return_value = stream
    agent._create_request_anthropic_client = lambda *a, **k: agent._anthropic_client

    agent._interruptible_streaming_api_call({})
    assert deltas == []
    release_pending(agent)
    assert "".join(deltas) == ANSWER


def _sse(body):
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]


@pytest.mark.asyncio
async def test_api_server_streams_the_kept_answer_once(monkeypatch):
    """Krema and Jabis read the API server's SSE: the held answer goes out once, KEEP never."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from gateway.config import PlatformConfig
    from gateway.platforms.api_server import APIServerAdapter

    script = [ToolCall("todo_list", {}), Text(ANSWER), Text("KEEP")] * 2
    with FakeLLMServer(script) as srv:
        _home(srv.base_url)
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", lambda: {
            "model": "fake-model", "provider": "custom", "base_url": srv.base_url, "api_key": "sk-fake-e2e"})
        adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={}))
        app = web.Application()
        app["api_server_adapter"] = adapter
        app.router.add_post("/v1/chat/completions", adapter._handle_chat_completions)
        app.router.add_post("/v1/runs", adapter._handle_runs)
        app.router.add_get("/v1/runs/{run_id}/events", adapter._handle_run_events)
        async with TestClient(TestServer(app)) as client:
            chat = await client.post("/v1/chat/completions", json={
                "model": "fake-model", "stream": True, "messages": [{"role": "user", "content": "port?"}]})
            chunks = [c["choices"][0]["delta"].get("content") for c in _sse(await chat.text()) if c.get("choices")]
            started = await client.post("/v1/runs", json={"input": "port?"})
            run_id = (await started.json())["run_id"]
            async with client.get(f"/v1/runs/{run_id}/events", timeout=30) as stream:
                events = _sse(await stream.text())

    assert len(srv.main_requests()) == 6
    streamed = "".join(c for c in chunks if c)
    assert streamed.strip() == ANSWER and "KEEP" not in streamed
    run_deltas = "".join(e.get("delta") or "" for e in events if e.get("event") == "message.delta")
    assert run_deltas.strip() == ANSWER and "KEEP" not in run_deltas
    assert [e.get("output") for e in events if e.get("event") == "run.completed"] == [ANSWER]


def test_a_plugin_held_turn_publishes_the_kept_answer_rewritten():
    """With a ``hold_stream`` transform loaded, KEEP still publishes the held answer, rewritten."""
    from hermes_cli import plugins
    from run_agent import AIAgent
    from tests.fakes.redactor_plugin import REWRITE, redactor_home, redactor_turn

    with FakeLLMServer(redactor_turn() + [Text("KEEP")]) as srv:
        redactor_home(Path(os.environ["HERMES_HOME"]), srv.base_url, hold=True)
        plugins._reset_plugin_managers_for_tests()
        try:
            agent = AIAgent(base_url=srv.base_url, api_key="sk-fake-e2e", provider="custom", model="fake-model",
                            quiet_mode=True, skip_context_files=True, skip_memory=True, enabled_toolsets=["todo"])
            shown: list = []
            agent.stream_delta_callback = shown.append
            result = agent.run_conversation("show me the config")
        finally:
            plugins._reset_plugin_managers_for_tests()

    assert result["final_response"] == REWRITE and [t for t in shown if t] == []


def test_budget_exhaustion_after_the_note_publishes_the_held_answer():
    from run_agent import AIAgent

    with FakeLLMServer([ToolCall("todo_list", {}), Text(ANSWER)]) as srv:
        _home(srv.base_url)
        agent = AIAgent(base_url=srv.base_url, api_key="sk-fake-e2e", provider="custom", model="fake-model",
                        quiet_mode=True, skip_context_files=True, skip_memory=True, enabled_toolsets=["todo"],
                        max_iterations=2)
        result = agent.run_conversation("change the port to 8080")
        assert len(srv.main_requests()) == 2

    assert result["final_response"] == ANSWER
    tail = result["messages"][-1]
    assert tail["role"] == "assistant" and tail["content"] == ANSWER and not tail.get("display_kind")


def test_a_stop_while_the_model_answers_the_note_keeps_the_held_answer_hidden(monkeypatch):
    """The user stops the turn after the answer was held: the held answer stays off screen (주인님 2026-12-01)."""
    from agent import turn_stop_gates
    from run_agent import AIAgent

    hold = turn_stop_gates.crema_finish_check.hold_answer

    def hold_then_stop(agent, *args):
        held = hold(agent, *args)
        agent.interrupt()
        return held

    monkeypatch.setattr(turn_stop_gates.crema_finish_check, "hold_answer", hold_then_stop)
    with FakeLLMServer([ToolCall("todo_list", {}), Text(ANSWER), Text("KEEP")]) as srv:
        _home(srv.base_url)
        agent = AIAgent(base_url=srv.base_url, api_key="sk-fake-e2e", provider="custom", model="fake-model",
                        quiet_mode=True, skip_context_files=True, skip_memory=True, enabled_toolsets=["todo"])
        deltas: list = []
        agent.stream_delta_callback = deltas.append
        result = agent.run_conversation("change the port to 8080")
        assert len(srv.main_requests()) == 2

    assert result["interrupted"]
    assert not "".join(d for d in deltas if d).strip()
    rows = [m for m in result["messages"] if m.get("role") == "assistant" and m.get("content") == ANSWER]
    assert len(rows) == 1 and rows[0].get("display_kind") == "hidden"
    assert not any("not shown to the user" in str(m.get("content")) for m in result["messages"])


@pytest.mark.parametrize("text, keep", [
    ("KEEP", True), ("KEEP.", True), ("**KEEP**", True), ("`KEEP`", True), ("KEEP\nNEXT_INPUT: 다음 할 일", True),
    ("KEEP\n\nCHAT_TITLE: 포트 변경", True), ("KEEP 합니다", False), ("KEEP\n추가로 확인했습니다", False), ("keep", False),
])
def test_keep_as_models_write_it(text, keep):
    """운영 점검 2026-12-03: 'KEEP.' or KEEP with the end lines put the word KEEP on screen."""
    from agent.crema_finish_check import _says_keep
    assert _says_keep(text) is keep
