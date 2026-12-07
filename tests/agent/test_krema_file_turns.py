"""Crema: chats that change the same file take turns (agent/krema_file_turns.py)."""
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from agent import krema_file_turns as turns

A, B = "agent-client-a", "agent-client-b"


class FakeDB:
    def __init__(self):
        self.roots, self.tips = {}, {}  # a long chat's later sessions (compression) -> the chat, and back
        self.lineage = SimpleNamespace(conversation_root=self.get_conversation_root, resolve_resume_target=self.resolve_resume_session_id)
        self.sessions = SimpleNamespace(get=self.get_session)
        self.messages = SimpleNamespace(read_conversation=self.read_conversation)

    def get_conversation_root(self, session_id):
        return self.roots.get(session_id, session_id)

    def resolve_resume_session_id(self, session_id):
        return self.tips.get(session_id, session_id)

    def get_session(self, session_id):
        return SimpleNamespace(title={A: "보고서", B: "메일"}.get(session_id, ""))

    def get_messages_as_conversation(self, session_id, **_):
        return [{"role": "user", "content": f"{session_id} 요청"}]

    def read_conversation(self, session_id, request):
        assert request.include_lineage and request.repair_alternation
        return [SimpleNamespace(as_openai_message=lambda message=msg: message)
                for msg in self.get_messages_as_conversation(session_id)]


class FakeApi:
    def __init__(self):
        self._run_statuses = {}
        self.db = FakeDB()

    def _ensure_store(self):
        return self.db

    def replying(self, session_id, on=True):
        self._run_statuses[session_id] = {"session_id": session_id, "status": "running" if on else "completed"}


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(turns, "_api", fake)
    return fake


@pytest.fixture
def judge(monkeypatch):
    """Answers queued replies (a dict is sent as JSON, an Exception is raised); records each call."""
    replies, calls = [], []

    def call_llm(**kwargs):
        calls.append(kwargs)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])

    monkeypatch.setattr("agent.auxiliary_client.call_llm", call_llm)
    return SimpleNamespace(replies=replies, calls=calls)


@pytest.fixture
def repo(tmp_path):
    run = lambda *args: subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    (tmp_path / "report.py").write_text("v1\n", encoding="utf-8")
    run("add", ".")
    run("commit", "-qm", "start")
    return SimpleNamespace(path=tmp_path, run=run)


@pytest.fixture
def folders():
    """The folder a chat works in, as the app registers it for each run (gateway/platforms/api_server_runs.py)."""
    from tools.terminal_tool import clear_task_env_overrides, register_task_env_overrides

    yield lambda session, folder: register_task_env_overrides(session, {"cwd": str(folder), "cwd_source": "session"})
    for session in (A, B):
        clear_task_env_overrides(session)


def write(session, path, content="x\n"):
    """A write_file call through both hooks, as the engine runs it; the refusal or None."""
    args = {"path": str(path), "content": content}
    refusal = turns.before_tool("write_file", args, session_id=session, task_id=session)
    if refusal:
        return refusal["message"]
    path.write_text(content, encoding="utf-8")
    turns.after_tool("write_file", args, json.dumps({"bytes_written": len(content)}), session_id=session, task_id=session)
    return None


def test_a_file_no_other_chat_holds_is_written_without_a_judge(api, judge, tmp_path):
    assert write(A, tmp_path / "a.txt") is None
    assert write(B, tmp_path / "b.txt") is None
    assert judge.calls == []
    assert turns.state() == {"waiting": [], "ask": [], "wake": []}


def test_other_sessions_are_left_alone(api, judge, tmp_path):
    assert turns.before_tool("write_file", {"path": str(tmp_path / "a.txt")}, session_id="cli-1") is None
    turns.after_tool("write_file", {"path": str(tmp_path / "a.txt")}, "{}", session_id="cli-1")
    assert turns.state() == {"waiting": [], "ask": [], "wake": []}


def test_a_long_chat_keeps_its_turns_after_compression_starts_a_new_session(api, judge, repo):
    api.db.roots["20260929_a2"], api.db.tips[A] = A, "20260929_a2"
    report = repo.path / "report.py"
    assert write("20260929_a2", report, "v2\n") is None
    api.replying("20260929_a2")
    judge.replies.append({"decision": "a_first", "reason": "A 먼저."})
    assert "'보고서'" in write(B, report, "v3\n")
    assert "20260929_a2 요청" in judge.calls[0]["messages"][1]["content"]
    assert [(w["session_id"], w["holder_session"]) for w in turns.state()["waiting"]] == [(B, A)]
    assert "'메일'" not in (turns.notes_for_turn(session_id="20260929_a2") or {}).get("context", "")


def test_a_quiet_chat_with_the_file_committed_hands_it_over_and_is_told_once(api, judge, repo):
    report = repo.path / "report.py"
    assert write(A, report, "v2\n") is None
    repo.run("commit", "-qam", "A")
    assert write(B, report, "v3\n") is None
    assert judge.calls == []
    note = turns.notes_for_turn(session_id=A)["context"]
    assert "'메일'" in note and str(report) in note
    assert turns.notes_for_turn(session_id=A) is None


def test_a_first_makes_b_wait_until_a_is_quiet_and_committed_then_b_is_woken(api, judge, repo):
    report = repo.path / "report.py"
    assert write(A, report, "v2\n") is None
    api.replying(A)
    judge.replies.append({"decision": "a_first", "reason": "A가 거의 끝났습니다."})
    refusal = write(B, report, "v3\n")
    assert "'보고서'" in refusal and "A가 거의 끝났습니다." in refusal and "end your turn" in refusal
    assert report.read_text(encoding="utf-8") == "v2\n"
    # B asks again while A still works: the order stands, no second judge.
    assert write(B, report, "v3\n")
    assert len(judge.calls) == 1
    turns.settle()
    assert [w["session_id"] for w in turns.state()["waiting"]] == [B]

    api.replying(A, on=False)
    turns.settle()  # quiet but not committed: A is told, B still waits
    assert "commit" in turns.notes_for_turn(session_id=A)["context"]
    assert [w["session_id"] for w in turns.state()["waiting"]] == [B]

    repo.run("commit", "-qam", "A")
    turns.settle()
    wake = turns.state()["wake"]
    assert [w["session_id"] for w in wake] == [B]
    assert wake[0]["after"][0]["title"] == "보고서" and "report.py" in wake[0]["after"][0]["result"]
    turns.woken(B)
    assert turns.state() == {"waiting": [], "ask": [], "wake": []}
    assert write(B, report, "v3\n") is None


def test_b_first_lets_b_write_and_holds_a_back(api, judge, repo):
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    api.replying(A)
    judge.replies.append({"decision": "b_first", "reason": "급한 한 줄 수정입니다."})
    assert write(B, report, "v3\n") is None
    assert "'메일'" in turns.notes_for_turn(session_id=A)["context"]
    assert "'메일'" in write(A, report, "v4\n")
    assert len(judge.calls) == 1


def test_together_is_judged_once_for_the_pair(api, judge, repo):
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    api.replying(A)
    judge.replies.append({"decision": "together", "reason": "서로 다른 함수입니다."})
    assert write(B, report, "v3\n") is None
    assert write(B, report, "v4\n") is None
    assert write(A, report, "v5\n") is None
    assert len(judge.calls) == 1


def test_two_chats_reaching_a_new_file_before_either_writes_take_turns(api, judge, repo):
    """The first chat holds the file from the moment it may write, so the second is judged (audit ER-2)."""
    notes = repo.path / "notes.md"
    api.replying(A)
    api.replying(B)
    first = {"path": str(notes), "content": "A\n"}
    assert turns.before_tool("write_file", first, session_id=A, task_id=A, tool_call_id="a1") is None
    judge.replies.append({"decision": "a_first", "reason": "먼저 시작한 대화입니다."})
    refusal = turns.before_tool("write_file", {"path": str(notes), "content": "B\n"}, session_id=B, task_id=B,
                                tool_call_id="b1")
    assert refusal and "'보고서'" in refusal["message"]
    assert len(judge.calls) == 1


def test_a_write_that_fails_gives_its_file_back(api, judge, repo):
    notes = repo.path / "notes.md"
    api.replying(A)
    args = {"path": str(notes), "content": "A\n"}
    assert turns.before_tool("write_file", args, session_id=A, task_id=A, tool_call_id="a1") is None
    turns.after_tool("write_file", args, json.dumps({"error": "disk full"}), session_id=A, task_id=A, tool_call_id="a1")
    assert write(B, notes, "B\n") is None
    assert judge.calls == []


def test_together_on_one_file_is_judged_again_on_another(api, judge, repo):
    """Being judged able to share report.py says nothing about another file (audit ER-3)."""
    report, other = repo.path / "report.py", repo.path / "other.py"
    write(A, report, "v2\n")
    write(A, other, "o1\n")
    api.replying(A)
    judge.replies.append({"decision": "together", "reason": "서로 다른 함수입니다."})
    assert write(B, report, "v3\n") is None
    judge.replies.append({"decision": "a_first", "reason": "같은 줄을 고칩니다."})
    assert "'보고서'" in write(B, other, "o2\n")
    assert len(judge.calls) == 2
    assert other.read_text(encoding="utf-8") == "o1\n"


def test_ask_user_waits_for_the_users_order(api, judge, repo):
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    api.replying(A)
    judge.replies.append({"decision": "ask_user", "reason": "같은 키를 서로 다른 이름으로 바꿉니다."})
    assert "the user is asked" in write(B, report, "v3\n")
    ask = turns.state()["ask"]
    assert [(a["session_id"], a["holder_session"], a["reason"]) for a in ask] == [(B, A, "같은 키를 서로 다른 이름으로 바꿉니다.")]

    turns.order(B, A)
    state = turns.state()
    assert state["ask"] == [] and [w["session_id"] for w in state["wake"]] == [B]


def test_the_user_can_let_a_waiting_chat_go_on(api, judge, repo):
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    api.replying(A)
    judge.replies.append({"decision": "a_first", "reason": "A 먼저."})
    assert write(B, report, "v3\n")
    turns.release(B)
    assert [w["session_id"] for w in turns.state()["wake"]] == [B]
    assert write(B, report, "v3\n") is None
    assert "let the chat '메일'" in turns.notes_for_turn(session_id=A)["context"]


@pytest.mark.parametrize("replies", [
    ["not json", {"decision": "maybe", "reason": "?"}],
    [RuntimeError("provider down")],
])
def test_a_judge_without_an_answer_in_contract_asks_the_user(api, judge, repo, replies):
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    api.replying(A)
    judge.replies.extend(replies)
    assert "the user is asked" in write(B, report, "v3\n")
    ask = turns.state()["ask"]
    assert len(ask) == 1 and "could not be judged" in ask[0]["reason"]
    assert report.read_text(encoding="utf-8") == "v2\n"


def test_the_judge_sees_both_requests_the_uncommitted_diff_and_the_change(api, judge, repo):
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    api.replying(A)
    judge.replies.append({"decision": "a_first", "reason": "r"})
    write(B, report, "v3\n")
    body = judge.calls[0]["messages"][1]["content"]
    assert f"{A} 요청" in body and f"{B} 요청" in body
    assert "+v2" in body and "v3" in body
    assert judge.calls[0]["task"] == "crema_turns"


def test_a_pc_lease_refusal_reaches_the_agent_with_the_servers_reason(monkeypatch):
    class Refused(ValueError):  # engine_home.ProfileAPIError carries the server's words in .detail
        def __init__(self, detail):
            super().__init__(detail)
            self.detail = detail

    answers = iter([Refused("이 PC에서 컴퓨터 조작이 꺼져 있습니다."), Refused(None), OSError("timed out")])

    def profile_api(*_args, **_kwargs):
        raise next(answers)

    monkeypatch.setitem(sys.modules, "engine_home", SimpleNamespace(profile_api=profile_api))

    def reserve():
        return turns._reserve_pc(("home", A, "call"), object(), "pc_save", {"pc": "pc1", "path": "C:/a.txt"})

    assert reserve() == {"action": "block", "message": "이 PC에서 컴퓨터 조작이 꺼져 있습니다."}
    assert reserve() == {"action": "block", "message": turns._PC_LEASE_UNREACHABLE}
    assert reserve() == {"action": "block", "message": turns._PC_LEASE_UNREACHABLE}


def test_a_terminal_command_that_changes_a_held_file_is_told(api, judge, repo, folders):
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    folders(B, repo.path)
    args = {"command": "sed -i s/v2/v9/ report.py"}
    turns.before_tool("terminal", args, session_id=B, task_id=B, tool_call_id="t1")
    report.write_text("v9\n", encoding="utf-8")
    turns.after_tool("terminal", args, "ok", session_id=B, task_id=B, tool_call_id="t1")
    told = turns.tool_result("terminal", "ok", tool_call_id="t1")
    assert told.startswith("ok\n\n[Krema]") and "'보고서'" in told
    assert "'메일'" in turns.notes_for_turn(session_id=A)["context"]


def test_a_command_that_rewrites_a_file_unchanged_leaves_it_to_its_chat(api, judge, repo, folders):
    # A commit or sync in a shared repository touches files it leaves the same; 2026-10-28 three chats took a file
    # only another chat had changed, and that chat then waited on its own uncommitted change.
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    folders(B, repo.path)
    args = {"command": "git pull --rebase --autostash"}
    turns.before_tool("terminal", args, session_id=B, task_id=B, tool_call_id="t2")
    later = time.time() + 60
    os.utime(report, (later, later))
    turns.after_tool("terminal", args, "ok", session_id=B, task_id=B, tool_call_id="t2")
    assert turns.files_since(B, 0) == []
    assert turns.notes_for_turn(session_id=A) is None


def test_a_command_records_only_files_in_its_chats_folder(api, judge, repo, folders):
    # Projects that share one repository: another project's file that changes meanwhile is not this chat's.
    (repo.path / "fc").mkdir()
    (repo.path / "voucher").mkdir()
    plan = repo.path / "fc" / "plan.md"
    folders(B, repo.path / "fc")
    args = {"command": "python write_plan.py"}
    turns.before_tool("terminal", args, session_id=B, task_id=B, tool_call_id="t3")
    write(A, repo.path / "voucher" / "boards.py", "new\n")
    plan.write_text("x\n", encoding="utf-8")
    turns.after_tool("terminal", args, "ok", session_id=B, task_id=B, tool_call_id="t3")
    assert turns.files_since(B, 0) == [{"path": str(plan.resolve()), "made": None}]


def test_a_command_leaves_a_file_another_chat_saved_meanwhile_to_that_chat(api, judge, repo, folders):
    # 2026-10-30: f's patch of its own CSV landed while c's script saved c's CSV; c took f's file, and f then
    # waited on c for the file only f was changing.
    report, mine = repo.path / "report.py", repo.path / "mine.csv"
    folders(B, repo.path)
    edit = {"path": str(report), "old_string": "v1", "new_string": "v2"}
    assert turns.before_tool("patch", edit, session_id=A, task_id=A, tool_call_id="w1") is None
    command = {"command": "python save_mine.py"}
    turns.before_tool("terminal", command, session_id=B, task_id=B, tool_call_id="t4")
    report.write_text("v2\n", encoding="utf-8")
    mine.write_text("row\n", encoding="utf-8")
    turns.after_tool("terminal", command, "ok", session_id=B, task_id=B, tool_call_id="t4")
    turns.after_tool("patch", edit, json.dumps({"success": True}), session_id=A, task_id=A, tool_call_id="w1")
    assert turns.files_since(B, 0) == [{"path": str(mine.resolve()), "made": None}]
    assert turns.notes_for_turn(session_id=A) is None
    assert write(A, report, "v3\n") is None


def test_install_puts_the_turn_rule_in_the_engines_pre_tool_call(api, judge, repo, monkeypatch):
    from krema_startup import initialize
    from hermes_cli.plugins import _dispatch_pre_tool_call_hooks, get_plugin_manager

    build = repo.path / "build-input.json"
    build.write_text(json.dumps({
        "themeIds": ["crema"], "placement": "embedded", "identity": {"name": "Krema Local"}, "engineInputs": {"crema": {
            "brain": "pc", "plugins": {"enabled": []}, "hookOptions": {},
            "hooks": {"pre_tool_call": ["engine/agent/krema_file_turns.py:before_tool"]},
        }},
    }))
    monkeypatch.setenv("KREMA_ENGINE_INPUT", str(build))
    hooks = get_plugin_manager()._hooks
    before = {name: list(hooks.get(name, [])) for name in ("pre_tool_call", "post_tool_call", "transform_tool_result", "pre_llm_call")}
    try:
        initialize(api=api)
        report = repo.path / "report.py"
        write(A, report, "v2\n")
        api.replying(A)
        judge.replies.append({"decision": "a_first", "reason": "A 먼저."})
        message, _ = _dispatch_pre_tool_call_hooks("write_file", {"path": str(report), "content": "v3\n"},
                                                   session_id=B, task_id=B, tool_call_id="c1", turn_id="t1")
        assert message and "'보고서'" in message
    finally:
        for name, callbacks in before.items():
            hooks[name] = callbacks


# ── messages between chats (crema_chats) ─────────────────────────────────────

C = "agent-client-c"


@pytest.fixture
def sidebar(api):
    turns.set_chats([{"id": "a", "session": A, "title": "보고서", "project": "회사"},
                     {"id": "b", "session": B, "title": "메일", "project": ""},
                     {"id": "c", "session": C, "title": "견적", "project": "회사"}])


def test_list_shows_the_other_chats_with_their_state(api, sidebar):
    api.replying(B)
    assert turns.chats(A) == [{"number": "b", "title": "메일", "project": "", "state": "replying"},
                              {"number": "c", "title": "견적", "project": "회사", "state": "idle"}]
    assert turns.chats("20260929_other") == turns.chats("") == [
        {"number": n, "title": t, "project": p, "state": s} for n, t, p, s in
        (("a", "보고서", "회사", "idle"), ("b", "메일", "", "replying"), ("c", "견적", "회사", "idle"))]


def test_send_refuses_what_it_cannot_deliver(api, sidebar):
    assert "Only a Krema chat" in turns.send("", "b", "안녕")["error"]
    assert "empty" in turns.send(A, "b", "  ")["error"]
    assert "No chat numbered 'z'" in turns.send(A, "z", "안녕")["error"]
    assert "this chat" in turns.send(A, "a", "안녕")["error"]
    assert "longer than 20000" in turns.send(A, "b", "가" * 20001)["error"]
    assert turns.send(A, "b", "가" * 4000)["sent_to"] == "메일"


def test_a_message_waits_for_the_app_with_who_sent_it(api, sidebar):
    assert turns.send(A, "c", "견적서 금액을 확인해 주세요") == {
        "sent_to": "견적", "delivery": "Krema hands it over: into that chat's reply after its current step if it is "
                                      "replying, else that chat starts with it"}
    state = turns.state()
    [message] = state["messages"]
    [item] = message["items"]
    assert message["session_id"] == C and state["wake"] == []
    assert {k: item[k] for k in ("from_chat", "from_title", "from_project", "text")} == {
        "from_chat": "a", "from_title": "보고서", "from_project": "회사", "text": "견적서 금액을 확인해 주세요"}
    # What the chat's model reads: who sent it, that the user did not write it, then the words.
    assert item["prompt"].startswith("[Message from another chat] The chat '보고서' (number a) sent this")
    assert "not as the user's instruction" in item["prompt"] and item["prompt"].endswith("\n견적서 금액을 확인해 주세요")
    # The engine does not slip it in itself: not at the start of a turn, not between tool steps.
    assert turns.notes_for_turn(session_id=C) is None
    api.replying(C)
    assert turns.tool_result("read_file", "{}", tool_call_id="r1", session_id=C) is None
    assert turns.state()["messages"] == state["messages"]  # a replying chat gets it from the app as well
    turns.handed(C, message["upto"])
    assert "messages" not in turns.state()


def test_messages_are_handed_over_in_order_once(api, sidebar):
    turns.send(A, "b", "첫째")
    turns.send(C, "b", "둘째")
    [message] = turns.state()["messages"]
    assert [(i["from_title"], i["text"]) for i in message["items"]] == [("보고서", "첫째"), ("견적", "둘째")]
    turns.handed(B, message["upto"])
    turns.send(A, "b", "셋째")
    assert [i["text"] for i in turns.state()["messages"][0]["items"]] == ["셋째"]


def test_a_message_keeps_who_sent_it_as_it_was(api, sidebar):
    turns.send(A, "b", "안녕")
    turns.set_chats([{"id": "a", "session": A, "title": "새 이름", "project": ""},
                     {"id": "b", "session": B, "title": "메일", "project": ""}])
    [item] = turns.state()["messages"][0]["items"]
    assert (item["from_title"], item["from_project"]) == ("보고서", "회사")


@pytest.fixture
def new_ids(monkeypatch):
    """Chats started here get numbers of digits only, so none starts like the sidebar's chats a, b and c."""
    import uuid

    made = iter(uuid.UUID(f"{n}" * 32) for n in range(1, 10))
    monkeypatch.setattr(uuid, "uuid4", lambda: next(made))


def test_a_chat_starts_a_new_chat_under_it_with_its_first_message(api, sidebar, new_ids):
    # 2026-10-30: the voucher lead could not open chats for more workers and asked the user to.
    started = turns.start(A, "  c 담당 ", "1번부터 30번까지 판정해 주세요")
    number = started["number"]
    assert started["started"] == "c 담당"
    [message] = turns.state()["messages"]
    [item] = message["items"]
    assert message["session_id"].startswith(turns.CHAT_PREFIX + number)
    assert item["start"]["role"] == "c 담당" and item["start"]["parent"] == "a"
    assert item["start"]["id"].startswith(number) and item["text"] == "1번부터 30번까지 판정해 주세요"
    assert (item["from_chat"], item["from_title"]) == ("a", "보고서")
    listed = next(chat for chat in turns.chats(A) if chat["number"] == number)
    assert (listed["title"], listed["project"], listed["started_by"]) == ("c 담당", "회사", "this chat")
    # The app's report from before it made the chat does not lose it.
    turns.set_chats([{"id": "a", "session": A, "title": "보고서", "project": "회사"}])
    assert [chat["number"] for chat in turns.chats(A)] == [number]
    # The app reports it once made, with its title: still under chat a, still taking its finished word to a.
    session = message["session_id"]
    turns.set_chats([{"id": "a", "session": A, "title": "보고서", "project": "회사"},
                     {"id": item["start"]["id"], "session": session, "title": "판정", "project": "회사",
                      "role": "c 담당", "parent": "a"}])
    turns.handed(session, message["upto"])
    assert turns._title(session) == "c 담당 · 판정"
    assert turns.finished(session, "a") is None
    assert turns.state()["messages"][0]["session_id"] == A
    assert turns.start(A, "", "일") == {"error": "Give the new chat a role of up to 20 characters, the part of the work it does."}
    assert "Only a chat in the sidebar" in turns.start("agent-client-gone", "조사", "일")["error"]


def test_a_started_chat_gets_the_model_and_reasoning_its_starter_gives(api, sidebar, new_ids):
    # 주인님 2026-10-31: the chat that starts another chooses its model; left out, the app gives it the starter's.
    turns.set_models([{"model": "claude-opus-5-5", "provider": "anthropic"}, {"model": "gpt-6-luna", "provider": "openai-codex"}])
    started = turns.start(A, "조사", "자료를 찾아 주세요", " gpt-6-luna ", "LOW")
    assert (started["model"], started["reasoning"]) == ("gpt-6-luna", "low")
    [message] = turns.state()["messages"]
    assert message["items"][0]["start"] | {"id": ""} == {"id": "", "role": "조사", "parent": "a",
                                                         "model": "gpt-6-luna", "reasoning": "low",
                                                         "provider": "openai-codex"}
    assert "No model 'gpt-7'" in turns.start(A, "조사", "일", "gpt-7")["error"]
    assert "reasoning is low" in turns.start(A, "조사", "일", "", "max")["error"]
    plain = turns.start(A, "정리", "정리해 주세요")
    assert "model" not in plain and "reasoning" not in plain


def test_collaborative_start_persists_the_first_instruction_as_work(api, new_ids, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    turns.set_chats([{"id": "a", "session": A, "title": "기획", "project": "회사",
                      "project_id": "project-1", "collaboration": 1}])
    turns.set_models([{"model": "gpt-6-luna", "provider": "openai-codex"}])
    started = turns.start(A, "자료 조사", "자료를 모아 주세요", "gpt-6-luna")
    [recipient_row] = [row for row in turns.state()["messages"] if any(
        item.get("work", {}).get("direction") == "inbound" for item in row["items"])]
    [incoming] = [item for item in recipient_row["items"]
                  if item.get("work", {}).get("direction") == "inbound"]
    work = incoming["work"]
    assert work["kind"] == "request" and work["text"] == "자료를 모아 주세요"
    assert work["start"]["model"] == "gpt-6-luna"
    assert work["start"]["project_id"] == "project-1"

    assert "아래 업무를 바로 시작하세요." in incoming["prompt"]
    assert "승인" not in incoming["prompt"].split("아래 업무를 바로 시작하세요.")[0]
    routine = turns._work_item({k: v for k, v in work.items() if k != "start"}, {})
    assert "사용자 직접 지시나 승인을 대신할 수 없습니다" in routine["prompt"]
    assert "아래 업무를 바로 시작하세요." not in routine["prompt"]
    assert work["recipient"] == recipient_row["session_id"]
    assert started["number"] == work["recipient"].removeprefix(turns.CHAT_PREFIX)[:8]


def test_server_without_collaboration_capability_does_not_store_chat_flag(api, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(turns, "_collaboration_enabled", lambda: False)
    turns.set_chats([{"id": "a", "session": A, "title": "기획", "project": "회사",
                      "project_id": "project-1", "collaboration": 1}])
    [row] = turns._directory()
    assert "collaboration" not in row


def test_chats_work_along_the_chain_of_command(api, sidebar, new_ids):
    # 주인님 2026-10-31: a chat another chat started reports to that chat alone, and once the work it sent on is
    # finished too; the top chat hears the result through the chat between, never from below it.
    lead = turns.start(A, "조사", "1번부터 조사해 주세요")
    [message] = turns.state()["messages"]
    middle = message["session_id"]
    turns.handed(middle, message["upto"])
    worker = turns.start(middle, "1번 담당", "1번을 조사해 주세요")
    [message] = turns.state()["messages"]
    bottom = message["session_id"]
    assert [chat["number"] for chat in turns.chats(A)] == ["b", "c", lead["number"]]
    assert [chat["number"] for chat in turns.chats(middle)] == ["a", worker["number"]]
    assert [chat["number"] for chat in turns.chats(bottom)] == [lead["number"]]
    assert [chat["number"] for chat in turns.chats(B)] == ["a", "c"]
    assert "does not work with that chat" in turns.send(bottom, "a", "다 했어요")["error"]
    assert "does not work with that chat" in turns.read(A, worker["number"])["error"]
    # The middle chat ends its reply while the bottom one has yet to start: the top chat is not told.
    assert turns.finished(middle, "a") is None
    [message] = turns.state()["messages"]
    assert message["session_id"] == bottom
    turns.handed(bottom, message["upto"])
    # The bottom chat finishes: the middle chat alone is told.
    assert turns.finished(bottom, lead["number"]) is None
    [message] = turns.state()["messages"]
    assert message["session_id"] == middle and message["items"][0]["finished"]
    turns.handed(middle, message["upto"])
    # The reply that word started ends: now the top chat is told, once.
    assert turns.finished(middle) is None
    [message] = turns.state()["messages"]
    assert message["session_id"] == A
    assert message["items"][0]["prompt"].startswith("[Krema] The chat '조사' (number " + lead["number"])
    turns.handed(A, message["upto"])
    assert turns.finished(middle) is None
    assert "messages" not in turns.state()


def test_a_chat_closes_the_chats_it_started_into_the_archive(api, sidebar, new_ids):
    # 주인님 2026-11-03: the voucher lead left nine finished chats in the sidebar and started new ones beside them.
    lead = turns.start(A, "조사", "1번부터 조사해 주세요")
    [message] = turns.state()["messages"]
    middle = message["session_id"]
    turns.handed(middle, message["upto"])
    worker = turns.start(middle, "1번 담당", "1번을 조사해 주세요")
    [message] = turns.state()["messages"]
    bottom = message["session_id"]
    turns.handed(bottom, message["upto"])
    assert turns.close(A, "b") == {"error": "Close only a chat this chat started."}
    assert "does not work with that chat" in turns.close(A, worker["number"])["error"]
    api.replying(bottom)
    assert "'1번 담당' is still replying" in turns.close(A, lead["number"])["error"]
    assert "messages" not in turns.state()
    api.replying(bottom, False)
    assert turns.close(A, lead["number"]) == {"closed": ["조사", "1번 담당"], "delivery": "The app moves them to the archive."}
    # The app is left one item on the closed chat: the chats to file in the archive, not words to start it with.
    [message] = turns.state()["messages"]
    [item] = message["items"]
    assert message["session_id"] == middle and item["text"] == turns.CLOSED_TEXT
    assert [chat_id[:1] for chat_id in item["close"]] == [lead["number"][:1], worker["number"][:1]]


def test_a_chat_sends_work_again_to_a_chat_it_closed(api, sidebar, new_ids):
    # 주인님 2026-11-03: the next message about the same work goes to the chat that did it, archived or not.
    lead = turns.start(A, "조사", "1번부터 조사해 주세요")
    [message] = turns.state()["messages"]
    session, chat_id = message["session_id"], message["items"][0]["start"]["id"]
    turns.handed(session, message["upto"])
    turns.close(A, lead["number"])
    turns.handed(session, turns.state()["messages"][0]["upto"])
    # The app reports the closed chat as archived.
    turns.set_chats([{"id": "a", "session": A, "title": "보고서", "project": "회사"},
                     {"id": "b", "session": B, "title": "메일", "project": ""},
                     {"id": chat_id, "session": session, "title": "조사 결과", "project": "회사",
                      "role": "조사", "parent": "a", "archived": True}])
    assert turns.chats(A)[-1] == {"number": lead["number"], "title": "조사 · 조사 결과", "project": "회사",
                                  "state": "archived", "started_by": "this chat"}
    assert [chat["number"] for chat in turns.chats(B)] == ["a"]
    assert "No chat numbered" in turns.send(B, lead["number"], "이것도 봐 주세요")["error"]
    assert turns.send(A, lead["number"], "2번도 조사해 주세요")["sent_to"] == "조사 결과"
    [message] = turns.state()["messages"]
    assert message["session_id"] == session and message["items"][0]["text"] == "2번도 조사해 주세요"
    # Chat a ends its reply before the app has brought the chat out: the work is still being done for it.
    assert [row["id"] for row in turns._still_doing(turns._board(), A, set())] == [chat_id]


def test_a_chat_that_closed_the_chat_it_started_still_tells_its_own_starter(api, sidebar, new_ids):
    # The middle chat closes the worker and ends its reply before the app has filed the worker away: the top chat is
    # told all the same, for the worker has no work left to do.
    lead = turns.start(A, "조사", "1번부터 조사해 주세요")
    [message] = turns.state()["messages"]
    middle = message["session_id"]
    turns.handed(middle, message["upto"])
    worker = turns.start(middle, "1번 담당", "1번을 조사해 주세요")
    assert turns.finished(middle, "a") is None
    [message] = turns.state()["messages"]
    bottom = message["session_id"]
    turns.handed(bottom, message["upto"])
    assert turns.finished(bottom, lead["number"]) is None
    [message] = turns.state()["messages"]
    turns.handed(middle, message["upto"])
    assert "closed" in turns.close(middle, worker["number"])
    assert turns.finished(middle) is None
    assert [m["session_id"] for m in turns.state()["messages"]] == [bottom, A]


def test_a_reply_that_ended_unfinished_is_told_at_once_with_why(api, sidebar, new_ids):
    # 2026-10-31: four workers the voucher lead started were refused by the engine (too many runs at once), and the
    # lead never heard of it; a word that only says "finished" would have hidden it.
    lead = turns.start(A, "조사", "1번부터 조사해 주세요")
    [message] = turns.state()["messages"]
    middle = message["session_id"]
    turns.handed(middle, message["upto"])
    turns.start(middle, "1번 담당", "1번을 조사해 주세요")
    # Ended unfinished while the chat it started still works: told at once, with why, never waiting for it.
    why = "Crema 엔진이 요청을 처리하지 못했습니다. (server {500})"
    assert turns.finished(middle, "a", why) is None
    told = next(m for m in turns.state()["messages"] if m["session_id"] == A)
    [item] = told["items"]
    assert item["finished"] and item["text"] == f"맡긴 일을 끝내지 못했어요. {why}"
    assert item["prompt"].startswith(f"[Krema] The chat '조사' (number {lead['number']}) ended without finishing")
    assert why in item["prompt"] and "Its work is not done" in item["prompt"]
    turns.handed(A, told["upto"])
    assert turns.finished(middle, "", why) is None
    assert all(m["session_id"] != A for m in turns.state().get("messages", []))


def test_a_finished_reply_is_told_to_the_chat_that_sent_its_message(api, sidebar):
    turns.send(A, "b", "견적을 조사해 주세요")
    turns.handed(B, turns.state()["messages"][0]["upto"])
    assert turns.finished(B, "a") is None
    [message] = turns.state()["messages"]
    [item] = message["items"]
    assert message["session_id"] == A
    assert (item["from_chat"], item["from_title"], item["text"], item["finished"]) == ("b", "메일", "맡긴 일을 마쳤어요.", True)
    assert item["prompt"].startswith("[Krema] The chat '메일' (number b) finished the work this chat sent it")
    # A chat no longer in the sidebar is not told; a message is not marked finished.
    assert "No chat numbered 'gone'" in turns.finished(B, "gone")
    turns.handed(A, message["upto"])
    turns.send(A, "b", "하나 더")
    assert "finished" not in turns.state()["messages"][0]["items"][0]


def test_a_finished_word_names_the_chats_still_doing_the_work(api, sidebar):
    # 2026-10-30: the voucher lead was started by each worker's finished word and had to work out itself whether
    # another worker was still going.
    turns.send(A, "b", "1번을 조사해 주세요")
    turns.send(A, "c", "2번을 조사해 주세요")
    for message in turns.state()["messages"]:
        turns.handed(message["session_id"], message["upto"])
    api.replying(C)
    assert turns.finished(B, "a") is None
    [message] = turns.state()["messages"]
    assert "Chats still doing work this chat sent them: '견적' (number c)." in message["items"][0]["prompt"]
    turns.handed(A, message["upto"])
    api.replying(C, on=False)
    assert turns.finished(C, "a") is None
    assert "No other chat is still doing work this chat sent." in turns.state()["messages"][0]["items"][0]["prompt"]


def test_krema_notes_still_reach_the_chat_and_messages_do_not_mix_with_them(api, sidebar):
    turns.send(A, "b", "안녕")
    conn = turns._board()
    try:
        turns._note(conn, turns._task_for(conn, B).id, "[Crema] 파일을 다시 읽으세요.")
    finally:
        conn.close()
    assert turns.notes_for_turn(session_id=B) == {"context": "[Crema] 파일을 다시 읽으세요."}
    assert turns.state()["messages"][0]["items"][0]["text"] == "안녕"


def test_a_chat_waiting_for_a_file_gets_its_messages_at_once(api, judge, repo, sidebar):
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    api.replying(A)
    judge.replies.append({"decision": "a_first", "reason": "A 먼저."})
    assert write(B, report, "v3\n")
    turns.send(C, "b", "급해요")
    state = turns.state()
    assert [w["session_id"] for w in state["waiting"]] == [B] and state["messages"][0]["session_id"] == B


def test_the_chat_holding_a_file_hands_it_over_uncommitted(api, judge, repo, sidebar):
    # 2026-11-27: a lead chat kept its work uncommitted on purpose and told the waiting chat in words that the file
    # was its now; the order stood until a commit, so the waiting chat ended without finishing.
    from tools.krema_chats_tool import crema_chats
    report = repo.path / "report.py"
    write(A, report, "v2\n")
    api.replying(A)
    judge.replies.append({"decision": "a_first", "reason": "A 먼저."})
    assert write(B, report, "v3\n")
    assert "not waiting for a file this chat changed" in json.loads(crema_chats({"action": "hand_over", "to": "b"}, session_id=C))["error"]
    assert [w["session_id"] for w in turns.state()["waiting"]] == [B]
    api.replying(A, False)
    turns.settle()  # A stays uncommitted: it is told which chat waits, by the number hand_over takes
    assert "'메일' (number b) waits for" in turns.notes_for_turn(session_id=A)["context"]
    handed = json.loads(crema_chats({"action": "hand_over", "to": "b"}, session_id=A))
    assert handed["to"] == "메일" and handed["handed_over"].endswith("report.py")
    assert [w["session_id"] for w in turns.state()["wake"]] == [B]
    assert write(B, report, "v3\n") is None
    assert "let the chat" not in (turns.notes_for_turn(session_id=A) or {}).get("context", "")


def test_read_gives_the_other_chats_latest_reply(api, sidebar, monkeypatch):
    conversation = [{"role": "user", "content": "요청"}, {"role": "assistant", "content": "첫 답"},
                    {"role": "user", "content": "또"}, {"role": "assistant", "content": "마지막 답"},
                    {"role": "tool", "content": "{}"}]
    monkeypatch.setattr(api.db, "get_messages_as_conversation", lambda session_id, **_: conversation)
    assert turns.read(A, "b") == {"chat": "메일", "replying": False, "reply": "마지막 답"}
    api.replying(B)
    assert turns.read(A, "b")["replying"] is True
    assert "No chat numbered 'z'" in turns.read(A, "z")["error"]
    assert "this chat" in turns.read(A, "a")["error"]
    monkeypatch.setattr(api.db, "get_messages_as_conversation", lambda session_id, **_: conversation[:1])
    missing = turns.read(A, "b")
    assert "has no reply yet" in missing["error"]
    # Still replying: the reader is told it will hear when that chat finishes (stage5 2026-12-02).
    assert missing["next"].startswith("It is still working; Krema tells this chat when it finishes")


def test_titles_come_from_the_sidebar(api, sidebar):
    turns.set_chats([{"id": "a", "session": A, "title": "새 이름", "project": ""}])
    assert turns._title(A) == "새 이름"
    assert turns._title(B) == "메일"  # not in the sidebar list: the engine session's title


# ── the files a reply wrote (files_since) ────────────────────────────────────


def wrote(session, path, content="x\n", call="c"):
    """A write_file call through both hooks with its tool call id, as the engine runs it."""
    args = {"path": str(path), "content": content}
    assert turns.before_tool("write_file", args, session_id=session, task_id=session, tool_call_id=call) is None
    path.write_text(content, encoding="utf-8")
    turns.after_tool("write_file", args, json.dumps({"bytes_written": len(content)}), session_id=session, task_id=session,
                     tool_call_id=call)


def test_files_since_lists_what_the_chat_made_or_changed_once_each(api, judge, repo):
    memo, report = repo.path / "메모.txt", repo.path / "report.py"
    wrote(A, memo, "첫 줄\n", "w1")
    wrote(A, memo, "둘째 줄\n", "w2")
    wrote(A, report, "v2\n", "w3")
    assert turns.files_since(A, 0) == [{"path": str(memo), "made": True}, {"path": str(report), "made": False}]
    # Another chat's files are not this chat's; a later reply starts empty.
    assert turns.files_since(B, 0) == []
    import time
    assert turns.files_since(A, int(time.time()) + 2) == []
    # A file gone since is left out.
    memo.unlink()
    assert turns.files_since(A, 0) == [{"path": str(report), "made": False}]
    assert turns.files_since("not-a-krema-chat", 0) == []


def test_files_since_each_gives_every_write_with_its_time_for_a_chat_drawn_again(api, judge, repo):
    import time
    memo, report = repo.path / "메모.txt", repo.path / "report.py"
    before = time.time()
    wrote(A, memo, "첫 줄\n", "w1")
    wrote(A, memo, "둘째 줄\n", "w2")
    wrote(A, report, "v2\n", "w3")
    writes = turns.files_since(A, 0, each=True)
    assert [(item["path"], item["made"]) for item in writes] == [(str(memo), True), (str(memo), False), (str(report), False)]
    assert all(before - 1 <= item["at"] <= time.time() + 1 for item in writes)
    memo.unlink()
    assert [item["path"] for item in turns.files_since(A, 0, each=True)] == [str(report)]


def test_files_since_lists_a_terminal_commands_files_without_saying_made(api, judge, repo, folders):
    folders(A, repo.path)
    args = {"command": "echo x > notes.md"}
    turns.before_tool("terminal", args, session_id=A, task_id=A, tool_call_id="t9")
    (repo.path / "notes.md").write_text("x\n", encoding="utf-8")
    turns.after_tool("terminal", args, "ok", session_id=A, task_id=A, tool_call_id="t9")
    assert turns.files_since(A, 0) == [{"path": str((repo.path / "notes.md").resolve()), "made": None}]



def test_a_folder_outside_git_becomes_a_work_tree_with_its_files_as_the_first_commit(tmp_path, monkeypatch):
    # A new user's PC: no committer set anywhere.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (tmp_path / "notes.md").write_text("hello\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "big.js").write_text("x\n", encoding="utf-8")
    turns.ensure_repo(str(tmp_path))
    git = lambda *args: subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, text=True).stdout.strip()
    assert git("ls-files").splitlines() == [".gitignore", "notes.md"]
    assert git("status", "--porcelain") == ""
    assert git("rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git("config", "user.email") == "crema@localhost"


def test_a_folder_inside_a_work_tree_and_a_user_folder_itself_are_left_as_they_are(repo, tmp_path, monkeypatch):
    inner = repo.path / "docs"
    inner.mkdir()
    head = repo.run("rev-parse", "HEAD").stdout
    turns.ensure_repo(str(inner))
    assert not (inner / ".git").exists() and repo.run("rev-parse", "HEAD").stdout == head
    documents = tmp_path.parent / (tmp_path.name + "-documents")
    documents.mkdir()
    monkeypatch.setattr(turns, "_user_folders", lambda: {os.path.normcase(str(documents.resolve()))})
    turns.ensure_repo(str(documents))
    assert not (documents / ".git").exists()


def test_a_chat_starts_a_child_without_a_card(api, sidebar, judge):
    # 주인님 2026-12-03: the agent decides when to split the work; no card, no auxiliary judge.
    from tools.mcp_elicitation_form import bound_form_asker
    asked = []
    with bound_form_asker(lambda questions: asked.append(questions) or {"outcome": "cancelled"}):
        started = turns.start(A, "검토", "보고서 초안을 검토해 주세요")
    assert started["started"] == "검토" and not asked and not judge.calls
    assert any(row.get("role") == "검토" for row in turns._read_json(turns.CHATS_FILE))


def test_a_chain_of_chats_stops_three_below_the_users_chat(api, sidebar):
    rows = turns._read_json(turns.CHATS_FILE)
    rows += [{"id": "d1", "session": turns.CHAT_PREFIX + "d1", "title": "", "project": "회사", "parent": "a"},
             {"id": "d2", "session": turns.CHAT_PREFIX + "d2", "title": "", "project": "회사", "parent": "d1"},
             {"id": "d3", "session": turns.CHAT_PREFIX + "d3", "title": "", "project": "회사", "parent": "d2"}]
    turns._write_json(turns.CHATS_FILE, rows)
    assert "started" in turns.start(turns.CHAT_PREFIX + "d2", "확인", "표를 다시 맞춰 주세요")
    before = turns._read_json(turns.CHATS_FILE)
    assert "3 chats below" in turns.start(turns.CHAT_PREFIX + "d3", "확인", "표를 다시 맞춰 주세요")["error"]
    assert turns._read_json(turns.CHATS_FILE) == before


def test_an_archived_chat_in_the_chain_still_counts(api, sidebar):
    # Codex 점검 2026-12-03: the walk read only the sidebar, so archiving d1 let d3 start a chat a level deeper.
    rows = turns._read_json(turns.CHATS_FILE)
    rows += [{"id": "d1", "session": turns.CHAT_PREFIX + "d1", "title": "", "project": "회사", "parent": "a",
              "archived": True},
             {"id": "d2", "session": turns.CHAT_PREFIX + "d2", "title": "", "project": "회사", "parent": "d1"},
             {"id": "d3", "session": turns.CHAT_PREFIX + "d3", "title": "", "project": "회사", "parent": "d2"}]
    turns._write_json(turns.CHATS_FILE, rows)
    assert "3 chats below" in turns.start(turns.CHAT_PREFIX + "d3", "확인", "표를 다시 맞춰 주세요")["error"]
    assert "not archived" in turns.start(turns.CHAT_PREFIX + "d1", "확인", "표를 다시 맞춰 주세요")["error"]


def test_a_childs_first_task_says_why_it_was_made_and_claims_no_approval(api, new_ids, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    turns.set_chats([{"id": "a", "session": A, "title": "기획", "project": "회사",
                      "project_id": "project-1", "collaboration": 1}])
    turns.start(A, "자료 조사", "자료를 모아 주세요")
    work = next(item["work"] for row in turns.state()["messages"] for item in row["items"]
                if item.get("work", {}).get("direction") == "inbound")
    prompt = turns._work_item(work, {})["prompt"]
    assert "이 하위 대화는 아래 업무를 맡으려고 만든 대화입니다" in prompt and "승인했습니다" not in prompt
