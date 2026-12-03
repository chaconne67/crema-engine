"""Crema: a /v1/runs agent is built under the profile's ``delegation.gateway_mode`` like a messaging-gateway agent.
"inline" makes the agent carry the delegate_task whose children finish inside the call: the chat app has nothing
that wakes a chat when a background result lands, so a detached result waited for the user's next message
(2026-12-03 Jabis 실제 대화). Without the setting the API surface keeps the background path."""

from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from tests.gateway.test_api_server_run_work_folder import _wait_done
from tests.gateway.test_api_server_runs import _create_runs_app, _make_adapter


@pytest_asyncio.fixture
async def adapter():
    adapter = _make_adapter()
    yield adapter
    await adapter.disconnect()


def _runs(monkeypatch, config):
    """The inline decision each agent the runs make is built under, in order."""
    from tools.delegate_tool_config import _GATEWAY_DELEGATION_INLINE

    built = []

    def agent(**kwargs):
        built.append(_GATEWAY_DELEGATION_INLINE.get())
        made = MagicMock()
        made.session_prompt_tokens = made.session_completion_tokens = made.session_total_tokens = 0
        made.run_conversation.return_value = {"final_response": "끝"}
        return made

    monkeypatch.setattr("run_agent.AIAgent", agent)
    monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", lambda: {"provider": "openai-codex"})
    monkeypatch.setattr("gateway.run._resolve_gateway_model", lambda: "gpt-test")
    monkeypatch.setattr("gateway.run._load_gateway_config", lambda: config)
    monkeypatch.setattr("hermes_cli.tools_config._get_platform_tools", lambda *_: {"delegation"})
    return built


async def _run(adapter, session):
    async with TestClient(TestServer(_create_runs_app(adapter))) as cli:
        resp = await cli.post("/v1/runs", json={"input": "나눠서 해 줘", "session_id": session})
        assert resp.status == 202
        assert (await _wait_done(cli, (await resp.json())["run_id"]))["status"] == "completed"


@pytest.mark.asyncio
async def test_an_inline_profile_builds_its_run_agent_to_join_delegations(adapter, monkeypatch):
    built = _runs(monkeypatch, {"delegation": {"gateway_mode": "inline"}})
    await _run(adapter, "chat-inline")
    assert built == [True]


@pytest.mark.asyncio
async def test_without_the_setting_a_run_agent_keeps_background_delegations(adapter, monkeypatch):
    built = _runs(monkeypatch, {})
    await _run(adapter, "chat-auto")
    assert built == [False]
