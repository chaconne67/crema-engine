"""서로 다른 계정에서 같은 대화 번호로 고객 상담을 이어 가는 경우."""
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from gateway.config import GatewayConfig
from gateway.session import SessionEntry, SessionStore
from hermes_constants import set_hermes_home_override, reset_hermes_home_override
from tests.fixtures.storage_seed import seed_session


SID = "agent-client-assistant"


@contextmanager
def profile(home):
    token = set_hermes_home_override(str(home))
    try:
        yield
    finally:
        reset_hermes_home_override(token)


@pytest.fixture
def shared(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    with patch.object(SessionStore, "_ensure_loaded"):
        store = SessionStore(sessions_dir=tmp_path / "sessions", config=GatewayConfig(multiplex_profiles=True))
    store._loaded = True
    homes = [tmp_path / "profiles" / name for name in ("one", "two")]
    now = datetime.now(timezone.utc)
    try:
        for home in homes:
            home.mkdir(parents=True)
            (home / "config.yaml").write_text("{}")
            key = f"agent:{home.name}:api_server:dm:{SID}"
            store._entries[key] = SessionEntry(key, SID, now, now)
            with profile(home):
                seed_session(store.persistence, SID, "api_server", session_key=key)
        yield store, *homes
    finally:
        store.close_all_db_handles()


def texts(store):
    return [row["content"] for row in store.load_transcript(SID)]


def test_same_assistant_id_keeps_each_accounts_history(shared):
    store, a, b = shared
    for home in (a, b):
        with profile(home):
            assert texts(store) == []
            store.append_to_transcript(SID, {"role": "user", "content": home.name})
    for home in (b, a):
        with profile(home):
            assert texts(store) == [home.name]


def test_failed_write_waits_for_its_own_profile(shared):
    store, a, b = shared
    with profile(a), patch.object(store, "_append_transcript_message", side_effect=OSError("busy")):
        store.append_to_transcript(SID, {"role": "user", "content": "pending"})
    with profile(b):
        store.append_to_transcript(SID, {"role": "user", "content": "second"})
        assert texts(store) == ["second"]
    with profile(a):
        store.append_to_transcript(SID, {"role": "assistant", "content": "recovered"})
        assert texts(store) == ["pending", "recovered"]


def test_missing_route_cannot_select_another_profiles_store(shared):
    store, a, b = shared
    with profile(a):
        store.append_to_transcript(SID, {"role": "user", "content": "first"})
    del store._entries[f"agent:{b.name}:api_server:dm:{SID}"]
    with profile(b):
        assert texts(store) == []


def test_unscoped_duplicate_has_no_default_owner(shared):
    store, a, b = shared
    with pytest.raises(RuntimeError, match="owning profile"):
        store.load_transcript(SID)


def test_compression_reroutes_only_the_active_profile(shared):
    store, a, b = shared
    from persistence.conversation.messages import NewMessage, ReplaceMode
    from tests.fixtures.storage_read import transcript_rows
    with profile(a), patch.object(store, "_save"):
        db = store.persistence
        db.sessions.end(SID, "compression")
        seed_session(db, "child", "api_server", parent_session_id=SID)
        db.messages.replace_transcript(
            "child", [NewMessage.from_live({"role": "user", "content": "summary"})], ReplaceMode.DESTRUCTIVE)
        store.append_to_transcript(SID, {"role": "assistant", "content": "follow-up"})
        assert [row["content"] for row in transcript_rows(db, "child")] == ["summary", "follow-up"]
    with profile(b):
        store.append_to_transcript(SID, {"role": "user", "content": "second"})
        assert texts(store) == ["second"]
    assert [entry.session_id for entry in store._entries.values()] == ["child", SID]


def test_concurrent_restores_stay_with_the_callers_profile(shared):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    store, a, b = shared
    barrier = Barrier(2)

    def run(home):
        with profile(home):
            store.append_to_transcript(SID, {"role": "user", "content": home.name})
            barrier.wait(timeout=15)
            return texts(store)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, [a, b])) == [["one"], ["two"]]


def test_failed_boot_recovery_replays_before_same_profiles_next_write(shared):
    from types import SimpleNamespace
    from gateway.shutdown_flush import recover_gateway_pending, spool_dropped_transcript_message

    store, a, b = shared
    with profile(a):
        assert spool_dropped_transcript_message(SID, {"role": "user", "content": "before"})
    runner = SimpleNamespace(config=store.config, session_store=store)
    with patch("gateway.run._multiplex_profile_homes", return_value=[("one", a), ("two", b)]), \
            patch("gateway.session_transcript.transcript_append_kwargs", side_effect=OSError("busy")) as blocked:
        assert recover_gateway_pending(runner) == 0
        blocked.assert_called_once()
    with profile(b):
        store.append_to_transcript(SID, {"role": "user", "content": "second"})
        assert texts(store) == ["second"]
    with profile(a):
        store.append_to_transcript(SID, {"role": "user", "content": "after"})
        from tests.fixtures.storage_read import transcript_rows
        assert [r["content"] for r in transcript_rows(store.persistence, SID)] == ["before", "after"]
        assert texts(store) == ["before\n\nafter"]
        assert not list((a / "pending_messages").glob("*.json"))
