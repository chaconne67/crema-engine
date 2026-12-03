"""agent.user_text (주인님 2026-12-02): a server account's own text is loaded by its grade. A developer's CUSTOM.md
('내 지침') and the persona menu that staff and FC choose both go last, before the runtime environment; neither
loads the account's SOUL.md or KREMA.md. Krema Local ("files") keeps both."""
import json
from unittest.mock import patch

import pytest

from agent import system_prompt as sp
from agent.prompt_builder import (
    CREMA_CUSTOM_HEADING, CREMA_DEFAULT_SPEECH, CREMA_PERSONA_HEADING, CREMA_PERSONA_MENU_HEADING, crema_persona_block,
)
from agent.system_prompt import build_system_prompt
from tests.agent.test_system_prompt import _make_agent


@pytest.fixture
def folders(tmp_path):
    home, project = tmp_path / "profile", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    (home / "SOUL.md").write_text("SOUL_SENTINEL")
    (home / "KREMA.md").write_text("OWN_SENTINEL")
    (home / "CUSTOM.md").write_text("CUSTOM_SENTINEL")
    (project / "KREMA.md").write_text("PROJECT_SENTINEL")
    return home, project


def _prompt(home, project, **overrides):
    with patch.object(sp, "_agent_home", return_value=home), \
            patch.object(sp, "resolve_context_cwd", return_value=str(project)):
        return build_system_prompt(_make_agent(valid_tool_names=["todo_list"], **overrides))


def test_files_mode_keeps_soul_and_krema_and_ignores_custom(folders):
    prompt = _prompt(*folders)
    for sentinel in ("SOUL_SENTINEL", "OWN_SENTINEL", "PROJECT_SENTINEL"):
        assert prompt.count(sentinel) == 1
    assert "CUSTOM_SENTINEL" not in prompt and CREMA_CUSTOM_HEADING not in prompt


def test_custom_mode_puts_only_the_developers_own_text_last(folders):
    prompt = _prompt(*folders, _user_text="custom")
    assert "SOUL_SENTINEL" not in prompt and "OWN_SENTINEL" not in prompt and CREMA_PERSONA_HEADING not in prompt
    assert prompt.count("PROJECT_SENTINEL") == 1
    assert (prompt.index("PROJECT_SENTINEL") < prompt.index("Conversation started:")
            < prompt.index(CREMA_CUSTOM_HEADING + "\n\nCUSTOM_SENTINEL") < prompt.index("# Runtime environment"))


def test_custom_mode_reaches_scheduled_runs_and_skips_an_empty_file(folders):
    home, project = folders
    scheduled = _prompt(home, project, _user_text="custom", skip_context_files=True, platform="cron")
    assert "CUSTOM_SENTINEL" in scheduled and "PROJECT_SENTINEL" not in scheduled
    (home / "CUSTOM.md").write_text("  \n")
    assert CREMA_CUSTOM_HEADING not in _prompt(home, project, _user_text="custom")


def test_custom_mode_speaks_formal_polite_by_default_ahead_of_the_developers_own_text(folders):
    """주인님 2026-12-03 (기본 말투는 '다·까'): a developer has no persona menu, so 합니다체 is said ahead of 내 지침,
    which comes after it and wins; with no 내 지침 the default stays. The other modes say their own speech level."""
    home, project = folders
    assert "합니다체" in CREMA_DEFAULT_SPEECH
    prompt = _prompt(home, project, _user_text="custom")
    assert prompt.count(CREMA_DEFAULT_SPEECH) == 1
    assert prompt.index(CREMA_DEFAULT_SPEECH) < prompt.index(CREMA_CUSTOM_HEADING + "\n\nCUSTOM_SENTINEL")
    (home / "CUSTOM.md").write_text("  \n")
    assert _prompt(home, project, _user_text="custom").count(CREMA_DEFAULT_SPEECH) == 1
    for mode in ("files", "persona"):
        assert CREMA_DEFAULT_SPEECH not in _prompt(home, project, _user_text=mode)


def test_persona_mode_renders_the_chosen_values_last_in_the_assistant_prompt(folders):
    home, project = folders
    values = {"agent_name": "루나", "address": "팀장님", "tone": "formal", "personality": "direct", "length": "detailed"}
    (home / ".persona.json").write_text(json.dumps(values, ensure_ascii=False))
    prompt = _prompt(home, project, _user_text="persona", _prompt_mode="assistant")
    block = crema_persona_block(values)
    assert prompt.rstrip().endswith(block)
    assert "SOUL_SENTINEL" not in prompt and "OWN_SENTINEL" not in prompt and "CUSTOM_SENTINEL" not in prompt
    assert prompt.count("PROJECT_SENTINEL") == 1
    for line in ("Your name is 루나.", '"팀장님"', "합니다체", "Direct:", "Detailed:"):
        assert line in block


def test_persona_menu_defaults_fill_a_missing_or_broken_file(folders):
    home, project = folders
    with patch("agent.prompt_builder.product_name", return_value="Jabis"):
        missing = _prompt(home, project, _user_text="persona")
        (home / ".persona.json").write_text("{not json")
        broken = _prompt(home, project, _user_text="persona")
        expected = crema_persona_block({})
    assert expected in missing and expected in broken
    assert expected.startswith(CREMA_PERSONA_MENU_HEADING)
    for line in ("Your name is Jabis.", "don't call them by a name or title", "합니다체", "Calm:"):
        assert line in expected
    assert "Short:" not in expected and "Detailed:" not in expected


def test_persona_names_stay_one_short_line():
    block = crema_persona_block({"agent_name": 'a"b\n' + "x" * 40, "address": "\n\n"})
    name_line = next(line for line in block.splitlines() if line.startswith("- Your name is"))
    assert name_line == "- Your name is ab " + "x" * 17 + "."
    assert "don't call them by a name or title" in block
