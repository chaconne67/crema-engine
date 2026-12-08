"""Krema: the server's rollout pause stops a scheduler tick (7단계 반영 A' renamed the variable that points to it)."""
import contextlib
import sys
import types

import pytest


@pytest.mark.parametrize("name", ["KREMA_ROLLOUT_DIR", "CREMA_ROLLOUT_DIR"])
def test_a_paused_rollout_stops_the_tick_under_either_variable_name(monkeypatch, name):
    from cron import scheduler_tick

    asked = []
    gate = types.ModuleType("rollout_gate")

    @contextlib.contextmanager
    def work():
        asked.append(True)
        yield False, None

    gate.work = work
    monkeypatch.setitem(sys.modules, "rollout_gate", gate)
    for other in ("KREMA_ROLLOUT_DIR", "CREMA_ROLLOUT_DIR"):
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "/run/rollout")
    monkeypatch.setattr(scheduler_tick, "_tick_admitted", lambda *a, **k: pytest.fail("the tick ran while paused"))
    assert scheduler_tick.tick(verbose=False) == 0
    assert asked == [True]
