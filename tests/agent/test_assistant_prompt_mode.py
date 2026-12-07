"""agent.prompt_mode (FC-CRM ADR 0026): "assistant" builds a lean prompt on Crema's work guidance (다이어트 4단계);
the default leaves Crema's untouched."""
from unittest.mock import patch

from agent.system_prompt import build_system_prompt
from tests.agent.test_system_prompt import _make_agent

_TOOLS = ["todo_list", "memory"]
_SOUL = "당신은 김FC님의 고객 관리 비서입니다."


def _prompt(**overrides):
    with patch("agent.system_prompt._pb.load_soul_md", return_value=_SOUL):
        return build_system_prompt(_make_agent(load_soul_identity=True, valid_tool_names=_TOOLS, **overrides))


def test_default_and_explicit_krema_mode_build_the_same_prompt():
    assert _prompt() == _prompt(_prompt_mode="crema")


def test_assistant_mode_leads_with_krema_guidance_and_drops_coding_scaffolding():
    """다이어트 4단계 (주인님 2026-12-02): Jabis gets the same principles and steering note first; SOUL.md follows the
    service instructions as the persona. Coding posture, profile line and runtime environment stay out, and so does
    Hermes' memory block (the memory tool's description carries it)."""
    lean, full = _prompt(_prompt_mode="assistant"), _prompt()
    assert lean.startswith(full[:full.index("Mid-turn user steering")])
    assert lean.index("# Principles") < lean.index("Mid-turn user steering") < lean.index("# Persona") < lean.index(_SOUL)
    assert "Conversation started:" in lean
    for krema_only in ("# Runtime environment", "Active profile"):
        assert krema_only in full
        assert krema_only not in lean
    assert "You have persistent memory" not in lean


def test_assistant_mode_lists_the_theme_skills_before_memory():
    """주인님 2026-12-02: Jabis carries the theme's skills as manuals, so the index sits in the volatile tier as in
    Crema's prompt (it follows memory changes there, not the cached prefix)."""
    index = "## Skills\nBefore a task a skill below matches, read it with skill_view(name)."
    with patch("agent.system_prompt._skills_prompt", return_value=index):
        lean = _prompt(_prompt_mode="assistant")
    assert lean.index("# Persona") < lean.index(index) < lean.index("Conversation started:")


def test_assistant_reads_service_own_and_project_instructions_once(tmp_path):
    from agent import system_prompt as sp
    home = tmp_path / "profile"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    (home / ".service-instructions.md").write_text("SERVICE_SENTINEL")
    (home / "KREMA.md").write_text("OWN_SENTINEL")
    (project / "CREMA.md").write_text("PROJECT_SENTINEL")
    # Real context loader and prompt builder. Only environment/identity probes are isolated.
    with patch.object(sp, "_agent_home", return_value=home), patch.object(sp, "resolve_context_cwd", return_value=str(project)):
        prompt = _prompt(_prompt_mode="assistant")
    assert prompt.count("SERVICE_SENTINEL") == 1
    assert prompt.count("OWN_SENTINEL") == 1
    assert prompt.count("PROJECT_SENTINEL") == 1
    assert (prompt.index("# Principles") < prompt.index("SERVICE_SENTINEL") < prompt.index("# Persona")
            < prompt.index("OWN_SENTINEL") < prompt.index("PROJECT_SENTINEL"))
    assert "# Runtime environment" not in prompt


def test_new_assistant_prompt_guidance_follows_request_tools_and_schedule():
    """A saved assistant prompt records its guidance range like Crema's: the same tools keep the saved bytes, a
    no_tools request gets the toolless principles, a scheduled run the scheduled form."""
    from agent.prompt_builder import krema_method_guidance
    from agent.system_prompt import effective_system_prompt, prompt_layout_patch, restore_prompt_layout
    from gateway.session_api_turn import api_execution

    built = _make_agent(_prompt_mode="assistant", load_soul_identity=True, platform="api_server", valid_tool_names=_TOOLS)
    with patch("agent.system_prompt._pb.load_soul_md", return_value=_SOUL):
        saved = build_system_prompt(built)
    same = _make_agent(_prompt_mode="assistant", platform="api_server", valid_tool_names=_TOOLS)
    restore_prompt_layout(same, prompt_layout_patch(built, saved))
    assert effective_system_prompt(same, saved) == saved
    same.valid_tool_names = []
    bare = effective_system_prompt(same, saved)
    assert krema_method_guidance([]) in bare and krema_method_guidance(_TOOLS) not in bare
    assert bare.endswith(saved[saved.index("# Persona"):])
    same.valid_tool_names = _TOOLS
    execution = api_execution.set({"crema_scheduled": True})
    try:
        wire = effective_system_prompt(same, saved)
    finally:
        api_execution.reset(execution)
    assert wire.startswith("# Scheduled run\n") and wire.count("# Scheduled run") == 1
    assert "Nobody can answer during a scheduled run" in wire and "Mid-turn user steering" not in wire
    assert _SOUL in wire


def test_assistant_prompts_saved_before_stage4_keep_their_bytes():
    """A Jabis chat saved before 다이어트 4단계 recorded an empty guidance range ([0, 0]) and starts with SOUL.md. Its
    requests keep the saved bytes, a no_tools one too; a scheduled run gets the scheduled-run note in front, as
    before (저장된 대화 확인 2026-12-02)."""
    from agent.system_prompt import PROMPT_LAYOUT_KEY, _prompt_digest, effective_system_prompt, restore_prompt_layout
    from gateway.session_api_turn import api_execution

    saved = (_SOUL + "\n\nYou have persistent memory, carried across sessions.\n\n# Service instructions\n\n"
             "SERVICE\n\nConversation started: Wednesday")
    service = saved.index("\n\n# Service instructions")
    layout = {"digest": _prompt_digest(saved), "guidance": [0, 0], "service": [service, service + 32], "route": ["", ""]}
    agent = _make_agent(_prompt_mode="assistant", platform="api_server", valid_tool_names=_TOOLS)
    restore_prompt_layout(agent, {PROMPT_LAYOUT_KEY: layout}, _TOOLS)
    assert effective_system_prompt(agent, saved) == saved
    agent.valid_tool_names = []
    assert effective_system_prompt(agent, saved) == saved
    execution = api_execution.set({"crema_scheduled": True})
    try:
        wire = effective_system_prompt(agent, saved)
    finally:
        api_execution.reset(execution)
    assert wire.startswith("# Scheduled run\n") and wire.endswith("\n\n" + saved)


def test_common_instructions_are_profile_scoped_and_use_existing_truncation(tmp_path):
    from agent.prompt_builder import build_context_files_prompt
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    # More than the plugin-section limit: the native context-file limit applies instead.
    (a / ".service-instructions.md").write_text("공통 지침\n" * 900 + "COMMON_END")
    (a / "KREMA.md").write_text("PRIVATE_A")
    (b / "KREMA.md").write_text("PRIVATE_B")
    first = build_context_files_prompt(skip_soul=True, home_override=a)
    second = build_context_files_prompt(skip_soul=True, home_override=b)
    assert "COMMON_END" in first and "PRIVATE_A" in first and "PRIVATE_B" not in first
    assert "PRIVATE_B" in second and "PRIVATE_A" not in second and "COMMON_END" not in second
