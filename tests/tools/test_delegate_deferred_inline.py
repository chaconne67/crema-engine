"""Crema: a session whose delegate_task is deferred behind Tool Search carries no delegate_task bytes in tools[], so
dispatch follows the gateway decision frozen on the agent at its first tool build (``agent_joins_delegation``).
An inline profile's deferred delegations otherwise detached and waited for the user's next message (2026-12-03)."""

from types import SimpleNamespace

from tools.delegate_tool import (
    DELEGATE_TASK_SCHEMA, _build_top_level_description, oneshot_delegate_function, session_joins_delegation,
)


def _delegate_tool(joined):
    function = {**DELEGATE_TASK_SCHEMA, "description": _build_top_level_description()}
    return {"type": "function", "function": oneshot_delegate_function(function) if joined else function}


def _agent(tools, inline):
    return SimpleNamespace(tools=tools, _delegation_inline=inline)


def test_a_deferred_delegate_task_follows_the_inline_decision():
    others = [{"type": "function", "function": {"name": "read_file", "description": "", "parameters": {}}}]
    assert session_joins_delegation(_agent(others, True)) is True
    assert session_joins_delegation(_agent(others, False)) is False
    assert session_joins_delegation(_agent([], None)) is False


def test_carried_delegate_task_bytes_still_decide():
    assert session_joins_delegation(_agent([_delegate_tool(joined=False)], True)) is False
    assert session_joins_delegation(_agent([_delegate_tool(joined=True)], False)) is True


def test_a_one_shot_session_keeps_its_own_fallback():
    agent = _agent([], True)
    agent._oneshot_session = True
    assert session_joins_delegation(agent) is False
