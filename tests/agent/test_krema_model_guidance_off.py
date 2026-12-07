"""Krema turns off Hermes' model-named guidance blocks by default (Krema system prompt diet, stage 2).

With neither ``agent.tool_use_enforcement`` nor ``agent.execution_guidance`` in config.yaml, a GPT or Gemini
conversation gets no tool-use enforcement, execution discipline or Google operational block. Setting one in
config.yaml still turns its block back on."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.agent_init import _apply_agent_section
from agent.prompt_builder import GOOGLE_MODEL_OPERATIONAL_GUIDANCE, TOOL_USE_ENFORCEMENT_GUIDANCE
from agent.system_prompt import build_system_prompt_parts
from hermes_cli.config import get_config_path, load_config_readonly

BLOCKS = {
    "tool_use_enforcement": TOOL_USE_ENFORCEMENT_GUIDANCE.strip()[:80],
    "execution_discipline": "# Execution discipline",
    "google": GOOGLE_MODEL_OPERATIONAL_GUIDANCE.strip()[:60],
}


def _blocks(model, agent_config=""):
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("agent:\n  environment_probe: false\n" + agent_config, encoding="utf-8")
    agent = SimpleNamespace(
        run_budget_seconds=1, load_soul_identity=False, skip_context_files=True,
        valid_tool_names=["terminal", "read_file", "search_files"], _kanban_worker_guidance="",
        _memory_store=None, _memory_manager=None, model=model, provider="", platform="api_server",
        pass_session_id=False, session_id="", _emit_status=lambda *_args, **_kwargs: None,
    )
    _apply_agent_section(agent, load_config_readonly())
    with (
        patch("agent.prompt_builder.load_soul_md", return_value=""),
        patch("agent.prompt_builder.build_environment_hints", return_value=""),
        patch("agent.prompt_builder.build_context_files_prompt", return_value=""),
    ):
        stable = build_system_prompt_parts(agent)["stable"]
    return {name for name, marker in BLOCKS.items() if marker in stable}


@pytest.mark.parametrize("model", ["gpt-6.2-sol", "gemini-3.1-pro-preview", "deepseek-v4-pro"])
def test_default_config_adds_no_model_named_block(model):
    assert _blocks(model) == set()


def test_config_can_turn_the_blocks_back_on():
    assert _blocks("gpt-6.2-sol", "  tool_use_enforcement: auto\n  execution_guidance: auto\n") == {
        "tool_use_enforcement", "execution_discipline"}
    assert _blocks("gemini-3.1-pro-preview", "  tool_use_enforcement: auto\n") == {"tool_use_enforcement", "google"}
