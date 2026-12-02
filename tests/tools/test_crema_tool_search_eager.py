"""Crema: a theme's exact up-front tool set (tools.tool_search.eager, 다이어트 5단계 2026-12-02). Jabis loads its
customer work's core and finds the rest with tool_search; Krema picks its own set the same way."""
import pytest

import tools.tool_search as tool_search
from tools.tool_search import BRIDGE_TOOL_NAMES, ToolSearchConfig, classify_tools, is_deferrable_tool_name


def _td(name):
    return {"type": "function", "function": {"name": name, "description": name,
                                             "parameters": {"type": "object", "properties": {}}}}


def _names(tool_defs):
    return [td["function"]["name"] for td in tool_defs]


@pytest.fixture
def registered(monkeypatch):
    monkeypatch.setattr(tool_search, "_registry_toolset", lambda name: None if name == "xx_unknown_tool" else "fake")


def test_an_eager_list_loads_only_its_tools_up_front(registered):
    cfg = ToolSearchConfig.from_raw({"eager": ["read_file", "crm_find", " "]})
    assert cfg.eager_tools == {"read_file", "crm_find"}
    defs = [_td(name) for name in ("read_file", "terminal", "crm_find", "clarify", "xx_unknown_tool")]
    visible, deferred = classify_tools(defs, cfg.effective_defer_tools, cfg.eager_tools)
    # A core tool outside the list defers too; a name nobody registered stays visible (never silently dropped).
    assert _names(visible) == ["read_file", "crm_find", "xx_unknown_tool"]
    assert _names(deferred) == ["terminal", "clarify"]
    assert not any(is_deferrable_tool_name(name, cfg.effective_defer_tools, cfg.eager_tools)
                   for name in BRIDGE_TOOL_NAMES)


def test_without_an_eager_list_hermes_rules_hold(registered):
    cfg = ToolSearchConfig.from_raw({})
    assert cfg.eager_tools is None
    assert not is_deferrable_tool_name("clarify", cfg.effective_defer_tools, cfg.eager_tools)
    assert ToolSearchConfig.from_raw({"eager": "read_file"}).eager_tools is None  # not a list: ignored
