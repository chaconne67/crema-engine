"""The messages endpoint serves the Krema screen's view of the engine's record (redesign stage 3, bundle 2)."""
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from agent.prompt_builder import STEER_DISPLAY_KIND
from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from hermes_constants import get_hermes_home
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_seed import seed_messages, seed_session

QUESTION = {"submission_id": "run_1", "krema_input_id": "input-1",
            "krema_display": {"text": "보고서 정리해 줘", "attachments": [{"id": "m1", "name": "a.png", "kind": "image"}]}}
IMAGE = "data:image/png;base64," + "A" * 4000


@pytest.fixture
def adapter(tmp_path, api_store):
    db = open_persistence(profile_scope(home=tmp_path))
    api_store(db)
    adapter = APIServerAdapter(PlatformConfig(enabled=True))
    adapter._home_stores[str(get_hermes_home())] = db
    yield adapter, db
    adapter._close_cached_session_dbs()
    db.close()


async def _rows(adapter, sid, query=""):
    app = web.Application()
    app.router.add_get("/api/sessions/{session_id}/messages", adapter._handle_session_messages)
    async with TestClient(TestServer(app)) as client:
        response = await client.get(f"/api/sessions/{sid}/messages{query}")
        assert response.status == 200
        return (await response.json())["data"]


@pytest.mark.asyncio
async def test_rows_carry_ids_and_display_info_and_hidden_rows_are_empty_but_keep_thinking(adapter):
    adapter, db = adapter
    sid = seed_session(db, "krema-view", "api_server")
    seed_messages(db, sid,
                  {"role": "user", "content": [{"type": "text", "text": "보고서 정리해 줘\n\n[안내] 끝줄"},
                                               {"type": "image_url", "image_url": {"url": IMAGE}}],
                   "display_metadata": QUESTION, "platform_message_id": "run_1"},
                  {"role": "assistant", "content": "held answer", "display_kind": "hidden", "reasoning": "thinking"},
                  {"role": "user", "content": "[System note] check", "display_kind": "hidden"},
                  {"role": "assistant", "content": "final answer", "display_metadata": {"next_input": "다음"}})
    rows = await _rows(adapter, sid, "?include_compacted=true&inline_images=false")
    question, held, note, answer = rows
    assert question["display_metadata"] == QUESTION and question["platform_message_id"] == "run_1"
    assert all(row["message_uid"] for row in rows)
    assert "base64" not in str(question["content"])  # inline_images=false: the image part is a placeholder
    # The held answer keeps its place, identity and thinking (the reopened chat's work line), never its words.
    assert set(held) == {"id", "session_id", "role", "timestamp", "display_kind", "platform_message_id",
                         "message_uid", "content", "reasoning", "reasoning_content"}
    assert held["content"] == "" and held["display_kind"] == "hidden" and held["reasoning"] == "thinking"
    assert note["content"] == "" and note["display_kind"] == "hidden" and "reasoning" not in note
    assert answer["content"] == "final answer" and answer["display_metadata"] == {"next_input": "다음"}
    assert "api_content" not in answer and "codex_message_items" not in answer
    # The default view keeps the stored image (the dashboard route's default).
    assert "base64" in str((await _rows(adapter, sid))[0]["content"])


@pytest.mark.asyncio
async def test_a_steer_row_shows_the_users_own_words(adapter):
    from agent.prompt_builder import steer_user_row

    adapter, db = adapter
    sid = seed_session(db, "krema-steer", "api_server")
    seed_messages(db, sid, steer_user_row("그것 말고 이것"))
    row = (await _rows(adapter, sid))[0]
    assert row["display_kind"] == STEER_DISPLAY_KIND and row["content"] != "그것 말고 이것"
    assert row["display_content"] == "그것 말고 이것"
