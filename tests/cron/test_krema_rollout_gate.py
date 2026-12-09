"""Krema: the server's rollout pause stops a scheduler tick."""
import contextlib
import sys
import types

import pytest


def test_a_paused_rollout_stops_the_tick(monkeypatch):
    from cron import scheduler_tick

    asked = []
    gate = types.ModuleType("rollout_gate")

    @contextlib.contextmanager
    def work():
        asked.append(True)
        yield False, None

    gate.work = work
    monkeypatch.setitem(sys.modules, "rollout_gate", gate)
    monkeypatch.setenv("KREMA_ROLLOUT_DIR", "/run/rollout")
    monkeypatch.setattr(scheduler_tick, "_tick_admitted", lambda *a, **k: pytest.fail("the tick ran while paused"))
    assert scheduler_tick.tick(verbose=False) == 0
    assert asked == [True]
