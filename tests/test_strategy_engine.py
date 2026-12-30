import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from history_option_data.storage.strategy_engine.journal import ResearchJournal, RunConflictError
from history_option_data.storage.strategy_engine.models import Decision, MarketEvent, MarketPoll, json_object
from history_option_data.storage.strategy_engine.runner import ResearchRunner
from history_option_data.storage.strategy_engine.strategies import CandleAuditStrategy


def _event(sequence, *, kind="candle", valid=True, event_id=None, at=None):
    return MarketEvent(
        sequence, event_id or f"event-{sequence}",
        at or datetime(2026, 12, 21, 4, 5, tzinfo=timezone.utc) + timedelta(minutes=sequence),
        kind, json_object({"valid": valid, "issue": "" if valid else "Missing one-minute candle"}),
    )


class ScriptedApi:
    def __init__(self, events, *, pending=False, source_id="fixture-v1"):
        self.events, self.pending, self.source_id = events, pending, source_id
        self.cursors = []

    def next_event(self, after):
        self.cursors.append(after)
        if self.pending:
            self.pending = False
            return MarketPoll("pending", "")
        if after == len(self.events):
            return MarketPoll("complete", self.source_id)
        return MarketPoll("event", self.source_id, self.events[after])


def _runner(tmp_path, market, strategy=None, *, resume=False, run_id="run"):
    journal = ResearchJournal(tmp_path / "research.sqlite")
    runner = ResearchRunner(run_id, strategy or CandleAuditStrategy(), market, journal,
                            {"fixture": "candles"}, resume=resume)
    return runner, journal


def test_runner_injects_strategy_and_never_exposes_market_api_to_it(tmp_path):
    class CountEvents:
        name, version = "all-events", "1"

        def configuration(self):
            return {"increment": 2}

        def initial_state(self):
            return {"count": 0}

        def on_event(self, event, state):
            state["count"] += 2
            return Decision("observe", f"Observed {event.kind}", json_object(state))

    events = [_event(1), _event(2, kind="execution"), _event(3, kind="timer")]
    audit, audit_journal = _runner(tmp_path, ScriptedApi(events), run_id="audit")
    custom, custom_journal = _runner(tmp_path, ScriptedApi(events), CountEvents(), run_id="custom")

    assert audit.run()["strategy_state"] == {"observations": 1, "valid": 1, "invalid": 0}
    assert custom.run()["strategy_state"] == {"count": 6}
    assert [row["decision"]["action"] for row in audit_journal.decisions("audit")] == ["observe", "skip", "skip"]
    assert len(custom_journal.decisions("custom")) == 3


def test_pending_wait_and_event_pacing_do_not_change_decisions(tmp_path):
    events = [_event(1), _event(2, valid=False)]
    fast, journal = _runner(tmp_path, ScriptedApi(events), run_id="fast")
    paced, _ = _runner(tmp_path, ScriptedApi(events, pending=True), run_id="paced")
    waits = []

    fast.run()
    result = paced.run(pending_wait=0.25, event_wait=1, wait=waits.append)

    assert waits == [0.25, 1, 1]
    assert result["state"] == "complete"
    assert result["strategy_state"] == {"observations": 2, "valid": 1, "invalid": 1}
    assert journal.decisions("fast") == journal.decisions("paced")
    assert not result["trade_eligible"]


def test_reopening_journal_restores_state_without_duplicate_decisions(tmp_path):
    events = [_event(1), _event(2)]
    runner, journal = _runner(tmp_path, ScriptedApi(events))
    assert runner.step() == "running"

    restarted_api = ScriptedApi(events)
    restarted, reopened = _runner(tmp_path, restarted_api)
    result = restarted.run()

    assert restarted_api.cursors == [1, 2]
    assert result["strategy_state"]["observations"] == 2
    assert [row["event"]["sequence"] for row in reopened.decisions("run")] == [1, 2]
    assert journal.snapshot("run")["cursor"] == 2
    completed_api = ScriptedApi(events)
    completed, _ = _runner(tmp_path, completed_api)
    assert completed.run()["state"] == "complete"
    assert completed_api.cursors == []


def test_strategy_failure_rolls_back_state_and_requires_explicit_resume(tmp_path):
    class FailingAudit(CandleAuditStrategy):
        def on_event(self, event, state):
            state["observations"] = 100
            raise RuntimeError("Strategy failed")

    events = [_event(1)]
    runner, journal = _runner(tmp_path, ScriptedApi(events), FailingAudit())
    with pytest.raises(RuntimeError, match="Strategy failed"):
        runner.step()
    failed = journal.snapshot("run")
    assert failed["cursor"] == 0
    assert failed["strategy_state"]["observations"] == 0
    assert failed["state"] == "failed"
    assert "Strategy failed" in failed["error"]
    assert journal.decisions("run") == []
    with pytest.raises(ValueError, match="explicitly resume"):
        _runner(tmp_path, ScriptedApi(events))

    resumed, _ = _runner(tmp_path, ScriptedApi(events), resume=True)
    assert resumed.run()["strategy_state"]["observations"] == 1


def test_journal_write_failure_is_not_reported_as_success(tmp_path, monkeypatch):
    runner, journal = _runner(tmp_path, ScriptedApi([_event(1)]))

    def disk_full(*args):
        raise OSError("Disk full")

    monkeypatch.setattr(journal, "commit", disk_full)
    with pytest.raises(OSError, match="Disk full"):
        runner.step()
    assert journal.snapshot("run")["cursor"] == 0
    assert journal.snapshot("run")["state"] == "failed"
    assert journal.decisions("run") == []


@pytest.mark.parametrize("event", [
    _event(3),
    _event(2, at=datetime(2026, 12, 20, tzinfo=timezone.utc)),
    _event(2, event_id="event-1"),
])
def test_rejects_gaps_old_timestamps_and_reused_ids_atomically(tmp_path, event):
    runner, journal = _runner(tmp_path, ScriptedApi([_event(1), event]))
    runner.step()

    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        runner.step()

    assert journal.snapshot("run")["cursor"] == 1
    assert journal.snapshot("run")["strategy_state"]["observations"] == 1
    assert len(journal.decisions("run")) == 1


def test_changed_source_is_rejected_before_strategy_evaluation(tmp_path):
    events = [_event(1), _event(2)]
    runner, journal = _runner(tmp_path, ScriptedApi(events))
    runner.step()

    class MustNotRun(CandleAuditStrategy):
        def on_event(self, event, state):
            pytest.fail("Changed source reached the strategy")

    restarted, _ = _runner(tmp_path, ScriptedApi(events, source_id="changed"), MustNotRun())
    with pytest.raises(ValueError, match="Market data changed"):
        restarted.step()
    assert journal.snapshot("run")["cursor"] == 1


def test_frozen_profile_rejects_changed_settings_on_restart_and_during_run(tmp_path):
    class ConfigurableAudit(CandleAuditStrategy):
        setting = 1

        def configuration(self):
            return {"setting": self.setting}

    strategy = ConfigurableAudit()
    runner, journal = _runner(tmp_path, ScriptedApi([_event(1)]), strategy)
    strategy.setting = 2
    with pytest.raises(ValueError, match="configuration changed during"):
        runner.step()
    assert journal.snapshot("run")["cursor"] == 0
    with pytest.raises(ValueError, match="configuration changed; use a new run ID"):
        _runner(tmp_path, ScriptedApi([_event(1)]), strategy, resume=True)


def test_keyboard_interrupt_pauses_and_preserves_checkpoint(tmp_path):
    runner, journal = _runner(tmp_path, ScriptedApi([_event(1), _event(2)]))

    def interrupt(delay):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        runner.run(event_wait=1, wait=interrupt)
    assert journal.snapshot("run")["state"] == "paused"
    assert journal.snapshot("run")["cursor"] == 1
    resumed, _ = _runner(tmp_path, ScriptedApi([_event(1), _event(2)]), resume=True)
    assert resumed.run()["cursor"] == 2


def test_concurrent_checkpoint_cannot_overwrite_committed_progress(tmp_path):
    runner, journal = _runner(tmp_path, ScriptedApi([_event(1), _event(2)]))
    runner.step()
    decision = Decision("observe", "Stale writer", "{}")
    with pytest.raises(RunConflictError):
        journal.commit("run", 0, "fixture-v1", _event(1), decision)
    assert journal.snapshot("run")["cursor"] == 1
    assert len(journal.decisions("run")) == 1


def test_event_payload_is_detached_and_trading_actions_are_rejected():
    event = _event(1)
    received = event.data
    received["valid"] = False
    assert event.data["valid"]

    with pytest.raises(ValueError, match="Trading is disabled"):
        Decision(**{"action": "place_order", "reason": "Not permitted", "state_json": "{}"})
    with pytest.raises(ValueError, match="time zone"):
        MarketEvent(1, "event", datetime(2026, 12, 21), "candle", "{}")
    with pytest.raises(ValueError):
        MarketEvent(1, "event", event.as_of, "candle", '{"value":NaN}')
