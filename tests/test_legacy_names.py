"""The old product names left in the engine, as scripts/check_crema_changes.py checks them."""

import importlib.util
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("inventory_check", ROOT / "scripts" / "check_crema_changes.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

HEADER = "old\twhat\tnew\tremove_by\tlimit"


def make_repo(tmp_path, files, rows):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for name, text in {**files, "LEGACY_NAMES.tsv": "\n".join([HEADER, *rows]) + "\n"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    return tmp_path


def test_the_engine_has_old_names_only_as_listed():
    assert check.legacy_name_problems() == []


def test_names_as_listed_pass(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "# Crema\nimport crema_startup\n"},
                     ["Crema\t\tKrema\t\t1", "crema_startup\t\t\t\t-"])
    assert check.legacy_name_problems(repo) == []


def test_a_new_name_or_more_of_a_bare_one_fails_new_files_counted(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "# Crema 크레마\n", ".gitignore": "build/\n"}, ["Crema\t\t\t\t1"])
    (repo / "new.py").write_text("crema_new = 1  # Crema\n", encoding="utf-8")
    (repo / "build").mkdir()
    (repo / "build" / "out.py").write_text("crema_built = 1\n", encoding="utf-8")
    (repo / "engine.git").mkdir()
    (repo / "engine.git" / "FETCH_HEAD").write_text("abc\t\t'abc' of /x/crema-engine\n", encoding="utf-8")
    problems = check.legacy_name_problems(repo)
    assert len(problems) == 2
    assert problems[0].startswith('새 옛 이름 "crema_new" 1곳(new.py)')
    assert problems[1].startswith('"Crema"이 1곳에서 2곳으로 늘었습니다')


def test_fewer_or_gone_ask_to_lower_and_writing_never_raises(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "# Crema\n# CREMA CREMA CREMA\n"},
                     ["Crema\t\tKrema\t\t3", "CREMA\t\t\t\t2", "crema_gone\t\t\t\t-"])
    problems = check.legacy_name_problems(repo)
    assert [problem.split(":")[0] for problem in problems] == [
        '"Crema"이 3곳에서 1곳으로 줄었습니다', '"CREMA"이 2곳에서 3곳으로 늘었습니다', '"crema_gone"이 더 없습니다']
    check.write_lower_legacy_limits(repo)
    assert (repo / "LEGACY_NAMES.tsv").read_text(encoding="utf-8") == "\n".join(
        [HEADER, "Crema\t\tKrema\t\t1", "CREMA\t\t\t\t2"]) + "\n"


def test_a_name_past_its_day_fails(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "crema_startup\n"}, ["crema_startup\t\t\t2026-12-31\t-"])
    assert check.legacy_name_problems(repo, "2026-12-31") == []
    assert check.legacy_name_problems(repo, "2027-01-01")[0].startswith(
        '"crema_startup"을 2026-12-31까지 없애기로 했는데 1곳 남았습니다')


def test_a_bare_name_without_a_limit_is_rejected(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "Crema"}, ["Crema\t\t\t\t-"])
    with pytest.raises(ValueError, match="limit is a number for a bare name"):
        check.legacy_name_problems(repo)
