"""Crema knowledge tools: handlers, reranking and think through the auxiliary model, and the
guidance in their descriptions."""
import json
from types import SimpleNamespace

import pytest

from agent.knowledge_store import KnowledgeStore
import tools.knowledge_tool as kt


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    KnowledgeStore._shared.clear()
    s = KnowledgeStore.open(tmp_path / "knowledge.db")
    monkeypatch.setattr(KnowledgeStore, "open", classmethod(lambda cls, path=None: s))
    yield s
    KnowledgeStore._shared.clear()


def _seed(store):
    for i in range(5):
        store.write(f"reference/주소-{i}", title=f"사이트 주소 {i}", body=f"사이트 주소 메모 {i}", sources=["chat:a"])
    store.write("incident/세금계산서-오류", title="세금계산서 발행 오류", body="사업자번호 누락이 원인. 거래처 정보 수정으로 해결.",
                sources=["chat:a"])


def test_write_adds_this_chat_as_a_source(store):
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "feedback/존댓말", "title": "보고서는 존댓말",
                                         "body": "사용자가 보고서 문체를 존댓말로 고쳐 줌", "sources": [],
                                         "authority": "user_said"}, session_id="agent-client-x"))
    assert out["result"] == "created"
    assert store.get("feedback/존댓말")["sources"] == ["chat:agent-client-x"]


@pytest.mark.parametrize("typo", [{"dates": "2026-10-01"}, {"authoritiy": "user_said"}, {"unknown": None}])
def test_write_rejects_undeclared_arguments_before_saving(store, typo):
    _seed(store)
    before = store.get("incident/세금계산서-오류")
    out = json.loads(kt.knowledge_write({"action": "timeline", "slug": "incident/세금계산서-오류",
                                         "summary": "다시 발생", **typo}, session_id="agent-client-x"))
    assert next(iter(typo)) in out["error"]
    assert store.get("incident/세금계산서-오류") == before
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "reference/새-주소", "title": "t",
                                         "body": "b", "sources": [], **typo}))
    assert "error" in out and "error" in json.loads(kt.knowledge_get({"slug": "reference/새-주소"}))


def test_write_errors_are_tool_errors():
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "people/x", "title": "t", "body": "b"}))
    assert "error" in out


def test_timeline_status_and_delete(store):
    _seed(store)
    kt.knowledge_write({"action": "timeline", "slug": "incident/세금계산서-오류", "summary": "다시 발생, 같은 방법으로 해결",
                        "date": "2026-10-02"})
    kt.knowledge_write({"action": "status", "slug": "reference/주소-0", "status": "superseded"})
    kt.knowledge_write({"action": "delete", "slug": "reference/주소-1"})
    page = json.loads(kt.knowledge_get({"slug": "incident/세금계산서-오류"}))
    assert page["timeline"][0]["summary"] == "다시 발생, 같은 방법으로 해결"
    assert "error" in json.loads(kt.knowledge_get({"slug": "reference/주소-1"}))


def test_writing_a_page_the_user_deleted_tells_the_agent(store):
    _seed(store)
    store.delete("reference/주소-2")  # Settings → 기억
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "reference/주소-2", "title": "사이트 주소 2",
                                         "body": "다시 배운 주소", "sources": ["chat:b"]}))
    assert "deleted by the user" in out["error"] and "another slug" in out["error"]
    assert "error" in json.loads(kt.knowledge_get({"slug": "reference/주소-2"}))
    # A page the agent deleted itself it may write again.
    kt.knowledge_write({"action": "delete", "slug": "reference/주소-3"})
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "reference/주소-3", "title": "사이트 주소 3",
                                         "body": "다시 배운 주소", "sources": ["chat:b"]}))
    assert out["result"] == "updated"


def test_search_reranks_in_balanced_mode_and_keeps_order_on_failure(monkeypatch, store):
    _seed(store)
    monkeypatch.setattr(kt, "_mode", lambda: "balanced")
    monkeypatch.setattr(kt, "_aux_json", lambda *a, **k: {"order": [3, 0]})
    reranked = json.loads(kt.knowledge_search({"queries": ["사이트 주소"]}))["results"]
    monkeypatch.setattr(kt, "_aux_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no model")))
    fused = json.loads(kt.knowledge_search({"queries": ["사이트 주소"]}))["results"]
    assert reranked[0]["slug"] == fused[3]["slug"] and reranked[1]["slug"] == fused[0]["slug"]


def test_light_mode_never_calls_the_model(monkeypatch, store):
    _seed(store)
    monkeypatch.setattr(kt, "_mode", lambda: "light")
    monkeypatch.setattr(kt, "_aux_json", lambda *a, **k: pytest.fail("model called in light mode"))
    assert json.loads(kt.knowledge_search({"queries": ["사이트 주소", "홈페이지 주소"]}))["results"]


def test_think_answers_from_pages(monkeypatch, store):
    _seed(store)
    seen = {}

    def fake(task, system, user, max_tokens=0):
        seen["user"] = user
        return {"answer": "사업자번호 누락이 원인입니다 [incident/세금계산서-오류]", "pages": ["incident/세금계산서-오류"],
                "conflicts": "", "unknown": ""}
    monkeypatch.setattr(kt, "_aux_json", fake)
    out = json.loads(kt.knowledge_think({"question": "세금계산서 오류 원인"}))
    assert out["pages"] == ["incident/세금계산서-오류"] and "incident/세금계산서-오류" in seen["user"]


def test_the_tool_descriptions_carry_the_notebook_guidance():
    """The notebook's instructions live in its tool descriptions only (다이어트 묶음 2026-12-02)."""
    from agent.system_prompt import _tool_guidance_block
    from tools.registry import registry
    assert _tool_guidance_block(SimpleNamespace(valid_tool_names={"knowledge_search", "knowledge_get",
                                                                   "knowledge_write"})) is None
    assert "knowledge_get" in registry.get_schema("knowledge_search")["description"]
    assert "user's language" in registry.get_schema("knowledge_write")["description"]


def test_memory_is_written_in_the_users_language():
    from tools.memory_tool import MEMORY_SCHEMA
    from agent.background_review import _MEMORY_REVIEW_PROMPT
    assert "language the user writes in" in MEMORY_SCHEMA["description"]
    assert "language the user writes in" in _MEMORY_REVIEW_PROMPT


def _free(monkeypatch, free=True):
    monkeypatch.setattr("hermes_cli.config.load_config_readonly", lambda: {"crema": {"free": free}})


def test_free_plan_keeps_the_notebook_but_writes_nothing_new(monkeypatch, store):
    _seed(store)
    _free(monkeypatch)
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "feedback/새것", "title": "t", "body": "b", "sources": ["x"]}))
    assert "subscription" in out["error"] and not any(p["slug"] == "feedback/새것" for p in store.list())
    assert json.loads(kt.knowledge_get({"slug": "incident/세금계산서-오류"}))["title"] == "세금계산서 발행 오류"


def test_free_plan_searches_by_words_only(monkeypatch, store):
    _seed(store)
    seen = []
    real = store.search
    monkeypatch.setattr(store, "search", lambda *a, **kw: seen.append(kw.get("meaning", True)) or real(*a, **kw))
    monkeypatch.setattr(kt, "_rerank", lambda question, results: results)
    _free(monkeypatch)
    assert json.loads(kt.knowledge_search({"queries": ["세금계산서"]}))["results"]
    _free(monkeypatch, free=False)
    kt.knowledge_search({"queries": ["세금계산서"]})
    assert seen == [False, True]



def test_write_keeps_where_a_file_is(store):
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "file/기획서", "title": "무료 연결 기획서",
                                         "body": "무료 연결 단계", "location": r"C:\docs\plan.md"}, session_id="s"))
    assert out["result"] == "created" and store.get("file/기획서")["location"] == r"C:\docs\plan.md"
    assert "error" in kt.knowledge_write({"action": "write", "slug": "file/빈", "title": "t", "body": "b"}, session_id="s")


def test_tool_descriptions_say_when_to_keep_a_file_and_how_to_link_it():
    from tools.registry import registry
    descriptions = {name: registry.get_schema(name)["description"] for name in ("knowledge_write", "knowledge_get")}
    assert "file/" in descriptions["knowledge_write"] and "Markdown link" in descriptions["knowledge_get"]


def test_search_results_keep_what_picks_a_page(store):
    """stage5 2026-12-02: no sources, tags, scores or confirmation dates; authority only when it is a rule."""
    store.write("feedback/보고서-문체", title="보고서 문체", body="보고서는 존댓말", sources=["chat:a"],
                authority="standing_instruction")
    store.write("reference/보고서-양식", title="보고서 양식", body="보고서 양식 주소", sources=["chat:a"],
                authority="user_said")
    results = json.loads(kt.knowledge_search({"queries": ["보고서"]}))["results"]
    assert results and all(set(r) <= set(kt.SEARCH_FIELDS) for r in results)
    by_slug = {r["slug"]: r for r in results}
    assert by_slug["feedback/보고서-문체"]["authority"] == "standing_instruction"
    assert "authority" not in by_slug["reference/보고서-양식"]
    assert {"slug", "title", "type", "status", "updated", "snippet"} <= set(by_slug["reference/보고서-양식"])


def test_get_gives_the_latest_timeline_and_sources(store):
    store.write("project/주간-보고", title="주간 보고", body="매주 금요일", sources=[f"file-{i}" for i in range(8)])
    for day in range(1, 13):
        store.add_timeline("project/주간-보고", f"{day}일 보고", date=f"2026-10-{day:02d}")
    page = json.loads(kt.knowledge_get({"slug": "project/주간-보고"}))
    assert page["timeline_total"] == 12 and len(page["timeline"]) == 10
    assert page["timeline"][0]["summary"] == "12일 보고"
    assert page["sources"] == [f"file-{i}" for i in range(3, 8)]
    assert len(store.get("project/주간-보고")["timeline"]) == 12  # the notebook keeps them all


def test_a_missing_page_says_how_to_find_it(store):
    assert json.loads(kt.knowledge_get({"slug": "reference/없음"}))["next"] == "Find the slug with knowledge_search."
    out = json.loads(kt.knowledge_write({"action": "timeline", "slug": "reference/없음", "summary": "x"}))
    assert "no page" in out["error"] and "action write makes a new page" in out["next"]
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "people/x", "title": "t", "body": "b"}))
    assert "next" not in out


def test_think_falls_back_to_search_when_the_model_fails(monkeypatch, store):
    _seed(store)
    monkeypatch.setattr(kt, "_aux_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no model")))
    out = json.loads(kt.knowledge_think({"question": "세금계산서 오류 원인"}))
    assert "no model" in out["error"] and "knowledge_search" in out["next"]


def test_free_plan_refusal_names_the_product(monkeypatch, store):
    _free(monkeypatch)
    out = json.loads(kt.knowledge_write({"action": "write", "slug": "feedback/x", "title": "t", "body": "b"}))
    assert "Krema subscription" in out["error"]


def test_write_says_where_a_preference_goes_and_a_server_file_location(monkeypatch):
    from tools.registry import registry
    description = registry.get_schema("knowledge_write")["description"]
    assert "go in memory" in description and "here as feedback/" in description
    monkeypatch.delenv("SERVICE_DIR", raising=False)
    assert registry.get_entry("knowledge_write").dynamic_schema_overrides() == {}
    monkeypatch.setenv("SERVICE_DIR", "/srv/service")
    location = registry.get_entry("knowledge_write").dynamic_schema_overrides()["parameters"]["properties"]["location"]
    assert "document_write" in location["description"] and "pc://" in location["description"]
    assert "this computer" in registry.get_schema("knowledge_write")["parameters"]["properties"]["location"]["description"]
