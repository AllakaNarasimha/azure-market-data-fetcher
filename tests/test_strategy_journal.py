import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from history_option_data.storage.strategy_engine.journal import ResearchJournal, ResearchJournalReader
from history_option_data.storage.strategy_engine.models import Decision, MarketEvent, MarketPoll, json_object
from history_option_data.storage.strategy_engine.runner import ResearchRunner
from history_option_data.storage.strategy_engine.strategies import CandleAuditStrategy

CHILD_IMPORTS = """
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from history_option_data.storage.strategy_engine.journal import ResearchJournal, ResearchJournalReader
from history_option_data.storage.strategy_engine.models import Decision, MarketEvent, json_object
"""


def _event(sequence):
    return MarketEvent(sequence, f"event-{sequence}", datetime(2026, 12, 21, 4, sequence, tzinfo=timezone.utc),
                       "candle", '{"valid":true,"issue":""}')


def _journal(tmp_path):
    journal = ResearchJournal(tmp_path / "journal.sqlite")
    journal.open_run("run", {"fixture": "multiprocess"}, {"count": 0})
    journal.commit("run", 0, "source", _event(1), Decision("observe", "First observation", '{"count":1}'))
    return journal


def _result(process):
    try:
        stdout, stderr = process.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise
    assert process.returncode == 0, stderr
    return json.loads(stdout)


def test_multiple_reader_processes_see_only_committed_decisions_while_writer_is_active(tmp_path):
    journal = _journal(tmp_path)
    code = CHILD_IMPORTS + """
reader = ResearchJournalReader(Path(sys.argv[1]))
print(json.dumps(reader.report("run")))
"""
    with closing(journal._connect()) as writer:
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO research_decisions VALUES (?, ?, ?, ?, ?)",
                       ("run", 2, "event-2", json_object(_event(2).to_dict()),
                        json_object(Decision("observe", "Second observation", '{"count":2}').to_dict())))
        writer.execute("UPDATE research_runs SET cursor=2, strategy_state=? WHERE run_id='run'", ('{"count":2}',))
        processes = [subprocess.Popen([sys.executable, "-c", code, str(journal.path)],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        for process in processes:
            result = _result(process)
            assert result["run"]["cursor"] == 1
            assert [row["event"]["sequence"] for row in result["decisions"]] == [1]
        writer.commit()

    refreshed = ResearchJournalReader(journal.path).report("run", after=1, limit=1)
    assert refreshed["run"]["cursor"] == 2
    assert refreshed["run"]["strategy_state"] == {"count": 2}
    assert [row["event"]["sequence"] for row in refreshed["decisions"]] == [2]


def test_compact_report_omits_option_quotes_without_changing_the_saved_event(tmp_path):
    journal = _journal(tmp_path)
    event = MarketEvent(
        2, "event-2", datetime(2026, 12, 21, 4, 2, tzinfo=timezone.utc), "candle",
        json_object({"close": 100, "options": [{"contract": "CE", "close": 5}],
                     "execution": {"fills": [{"contract": "CE"}]}}),
    )
    journal.commit("run", 1, "source", event, Decision("observe", "Second observation", '{"count":2}'))
    reader = ResearchJournalReader(journal.path)

    full = reader.report("run", after=1)
    compact = reader.report("run", after=1, include_options=False)
    assert full["decisions"][0]["event"]["data"]["options"] == [{"contract": "CE", "close": 5}]
    assert compact["decisions"][0]["event"]["data"] == {
        "close": 100, "execution": {"fills": [{"contract": "CE"}]},
    }
    assert compact["decisions"][0]["decision"] == full["decisions"][0]["decision"]
    assert reader.report("run", after=1) == full


def test_long_reader_transaction_does_not_block_another_writer_process(tmp_path):
    journal = _journal(tmp_path)
    code = CHILD_IMPORTS + """
journal = ResearchJournal(Path(sys.argv[1]))
event = MarketEvent(2, "event-2", datetime(2026, 12, 21, 4, 2, tzinfo=timezone.utc), "candle", "{}")
journal.commit("run", 1, "source", event, Decision("observe", "Second observation", '{"count":2}'))
print(json.dumps(journal.snapshot("run")))
"""
    with closing(ResearchJournalReader(journal.path)._connect()) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT cursor FROM research_runs WHERE run_id='run'").fetchone()[0] == 1
        process = subprocess.Popen([sys.executable, "-c", code, str(journal.path)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert _result(process)["cursor"] == 2
        assert reader.execute("SELECT cursor FROM research_runs WHERE run_id='run'").fetchone()[0] == 1
        reader.rollback()
        assert reader.execute("SELECT cursor FROM research_runs WHERE run_id='run'").fetchone()[0] == 2


def test_abrupt_process_exit_preserves_committed_checkpoint_and_discards_partial_transaction(tmp_path):
    path = tmp_path / "restart.sqlite"
    code = CHILD_IMPORTS + """
import os
from history_option_data.storage.strategy_engine.models import MarketPoll
from history_option_data.storage.strategy_engine.runner import ResearchRunner
from history_option_data.storage.strategy_engine.strategies import CandleAuditStrategy

class FirstEvent:
    def next_event(self, after):
        return MarketPoll("event", "source",
            MarketEvent(1, "event-1", datetime(2026, 12, 21, 4, 1, tzinfo=timezone.utc),
                        "candle", '{"valid":true,"issue":""}'))

journal = ResearchJournal(Path(sys.argv[1]))
runner = ResearchRunner("run", CandleAuditStrategy(), FirstEvent(), journal, {"fixture": "restart"})
runner.step()
connection = journal._connect()
connection.execute("BEGIN IMMEDIATE")
connection.execute("UPDATE research_runs SET cursor=99 WHERE run_id='run'")
os._exit(17)
"""
    child = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, timeout=15)
    assert child.returncode == 17, child.stderr
    reader = ResearchJournalReader(path)
    assert reader.snapshot("run")["cursor"] == 1
    assert reader.snapshot("run")["strategy_state"]["observations"] == 1

    class RemainingEvents:
        def next_event(self, after):
            assert after in (1, 2)
            return MarketPoll("event", "source", _event(2)) if after == 1 else MarketPoll("complete", "source")

    restarted = ResearchRunner("run", CandleAuditStrategy(), RemainingEvents(), ResearchJournal(path),
                               {"fixture": "restart"})
    assert restarted.run()["strategy_state"]["observations"] == 2
    assert [row["event"]["sequence"] for row in reader.decisions("run")] == [1, 2]


def test_reader_is_read_only_and_does_not_create_missing_journals(tmp_path):
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        ResearchJournalReader(missing).snapshot("run")
    assert not missing.exists()

    journal = _journal(tmp_path)
    with closing(ResearchJournalReader(journal.path)._connect()) as reader:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute("DELETE FROM research_runs")
    assert journal.snapshot("run")["cursor"] == 1


def test_series_returns_thinned_pnl_ending_on_the_last_event(tmp_path):
    journal = ResearchJournal(tmp_path / "journal.sqlite")
    journal.open_run("run", {"fixture": "series"}, {"count": 0})
    for sequence in range(1, 8):
        journal.commit("run", sequence - 1, "source", _event(sequence), Decision("observe", "x", '{"count":1}'))
    with closing(sqlite3.connect(journal.path)) as connection, connection:
        connection.executemany("INSERT INTO research_executions VALUES (?, ?, ?, ?, ?)", [
            ("run", sequence, "source", f"event-{sequence}", json.dumps({"pnl": sequence * 10, "daily_pnl": sequence}))
            for sequence in range(1, 8)])
    series = ResearchJournalReader(journal.path).series("run", max_points=3)
    assert [point["sequence"] for point in series] == [1, 4, 7]
    assert series[-1]["pnl"] == 70 and series[0]["as_of"].startswith("2026-12-21T04:01")
    with pytest.raises(ValueError, match="Unknown research run"):
        ResearchJournalReader(journal.path).series("missing")


def test_delete_run_removes_only_that_runs_rows(tmp_path):
    journal = _journal(tmp_path)
    journal.open_run("other", {"fixture": "keep"}, {"count": 0})
    with closing(sqlite3.connect(journal.path)) as connection, connection:
        connection.execute("INSERT INTO research_executions VALUES ('run', 1, 'source', 'event-1', '{}')")
    journal.delete_run("run")
    reader = ResearchJournalReader(journal.path)
    assert [run["run_id"] for run in reader.runs()] == ["other"]
    with closing(sqlite3.connect(journal.path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM research_decisions").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM research_executions").fetchone()[0] == 0
    with pytest.raises(ValueError, match="Unknown research run"):
        journal.delete_run("run")


def test_decision_table_filters_and_sorts_the_entire_run(tmp_path):
    journal = ResearchJournal(tmp_path / "table.sqlite")
    journal.open_run("run", {"fixture": "table"}, {})
    start = datetime(2026, 12, 21, 4, tzinfo=timezone.utc)
    for sequence in range(1, 126):
        event = MarketEvent(sequence, f"event-{sequence}", start + timedelta(minutes=sequence), "candle",
                            json_object({"valid": sequence != 125, "close": sequence}))
        decision = Decision("skip" if sequence == 125 else "observe",
                            "Missing" if sequence == 125 else "Normal", "{}",
                            json_object({"direction": "BULLISH", "research_signal": True}) if sequence == 125 else "{}")
        journal.commit("run", sequence - 1, "source", event, decision)
    reader = ResearchJournalReader(journal.path)

    page = reader.decision_table("run", offset=100, limit=25, sort="sequence", order="desc")
    assert page["total"] == 125
    assert [row["sequence"] for row in page["rows"]] == list(range(25, 0, -1))
    filtered = reader.decision_table("run", selected={"reason": ["Missing"]})
    assert filtered["total"] == 1
    assert filtered["rows"][0]["sequence"] == 125
    assert filtered["rows"][0]["quality"] == "Invalid"
    assert filtered["rows"][0]["direction"] == "BULLISH"
    assert filtered["rows"][0]["signal"] == "Yes"
    assert reader.decision_table("run", distinct="reason", selected={"reason": ["Missing"]}) == {
        "values": ["Missing", "Normal"]}
    assert reader.decision_table("run", selected={"reason": {"exclude": ["Normal"]}})["total"] == 1
    assert reader.decision_table("run", selected={"pnl": ["-"]})["total"] == 125
    with pytest.raises(ValueError, match="Invalid decision journal"):
        reader.decision_table("run", sort="sequence; DROP TABLE research_runs")
    with pytest.raises(ValueError, match="Invalid decision journal"):
        reader.decision_table("run", selected={"reason": "Missing"})
    with pytest.raises(ValueError, match="Unknown research run"):
        reader.decision_table("missing")


def test_decision_table_filters_trading_dates_across_pages_and_preserves_local_date(tmp_path):
    journal = ResearchJournal(tmp_path / "dates.sqlite")
    journal.open_run("run", {"fixture": "dates"}, {})
    start = datetime.fromisoformat("2026-12-21T09:20:00+05:30")
    moments = [start + timedelta(minutes=index) for index in range(125)]
    moments.extend([datetime.fromisoformat("2026-12-22T00:10:00+05:30"),
                    datetime.fromisoformat("2026-12-23T09:20:00+05:30")])
    for sequence, moment in enumerate(moments, 1):
        current = MarketEvent(sequence, str(sequence), moment, "candle", '{"valid":true}')
        journal.commit("run", sequence - 1, "source", current,
                       Decision("observe", "Next date" if sequence > 125 else "First date", "{}"))
    reader = ResearchJournalReader(journal.path)
    assert reader.decision_table("run", distinct="trading_date") == {
        "values": ["2026-12-21", "2026-12-22", "2026-12-23"]}
    filtered = reader.decision_table("run", selected={"trading_date": ["2026-12-22"]})
    assert filtered["total"] == 1
    assert filtered["rows"][0]["sequence"] == 126
    assert filtered["rows"][0]["trading_date"] == "2026-12-22"
    assert reader.decision_table("run", selected={"trading_date": {"exclude": ["2026-12-21"]}})["total"] == 2
    assert reader.decision_table("run", distinct="trading_date",
                                 selected={"reason": ["Next date"], "trading_date": ["2026-12-22"]}) == {
        "values": ["2026-12-22", "2026-12-23"]}
    page = reader.decision_table("run", sort="trading_date", order="desc", limit=1)
    assert page["rows"][0]["sequence"] == 127
    report = reader.report("run", limit=100, include_options=False)
    assert report["trading_dates"] == [
        {"date": "2026-12-21", "first_sequence": 1, "last_sequence": 125, "events": 125},
        {"date": "2026-12-22", "first_sequence": 126, "last_sequence": 126, "events": 1},
        {"date": "2026-12-23", "first_sequence": 127, "last_sequence": 127, "events": 1},
    ]
    selected = reader.report("run", trading_date="2026-12-22")
    assert [row["event"]["sequence"] for row in selected["decisions"]] == [126]
    last_page = reader.report("run", after=100, trading_date="2026-12-21")
    assert [row["event"]["sequence"] for row in last_page["decisions"]] == list(range(101, 126))
    with pytest.raises(ValueError, match="No journal events"):
        reader.report("run", trading_date="2026-12-24")
    with pytest.raises(ValueError):
        reader.report("run", trading_date="20261221")


def test_report_positions_cover_dates_independently_of_event_page(tmp_path, monkeypatch):
    journal = ResearchJournal(tmp_path / "positions.sqlite")
    journal.open_run("run", {"fixture": "positions"}, {})
    for sequence, (stamp, positions) in enumerate([
        ("2026-12-21T09:20:00+05:30", {"leg-1": {"status": "open", "pnl": 0}}),
        ("2026-12-21T15:25:00+05:30", {"leg-1": {"status": "closed", "pnl": 25}}),
        ("2026-12-22T09:20:00+05:30", {"leg-1": {"status": "open", "pnl": 10}}),
        ("2026-12-23T09:20:00+05:30", {}),
    ], 1):
        current = MarketEvent(sequence, str(sequence), datetime.fromisoformat(stamp), "candle",
                              json_object({"execution": {"positions": positions}}))
        journal.commit("run", sequence - 1, "source", current, Decision("observe", "Positions", "{}"))
    reader = ResearchJournalReader(journal.path)
    expected = [
        {"id": "leg-1", "selection_id": "2026-12-21:leg-1", "trading_date": "2026-12-21",
         "status": "closed", "pnl": 25},
        {"id": "leg-1", "selection_id": "2026-12-22:leg-1", "trading_date": "2026-12-22",
         "status": "open", "pnl": 10},
    ]
    assert reader.report("run", limit=1)["positions"] == expected
    assert reader.report("run", after=3, limit=1)["positions"] == expected
    assert reader.report("run", trading_date="2026-12-21", limit=1)["positions"] == expected[:1]
    assert reader.report("run", trading_date="2026-12-23")["positions"] == []
    multiple = reader.report("run", trading_dates=["2026-12-21", "2026-12-23"])
    assert [row["event"]["sequence"] for row in multiple["decisions"]] == [1, 2, 4]
    assert multiple["positions"] == expected[:1]
    assert [row["event"]["sequence"] for row in reader.report(
        "run", after=2, trading_dates=["2026-12-21", "2026-12-23"])["decisions"]] == [4]
    assert reader.report("run", trading_dates=[])["decisions"] == []
    assert reader.report("run", trading_dates=[])["positions"] == []
    for invalid in ("2026-12-21", [None], ["not-a-date"]):
        with pytest.raises(ValueError, match="Invalid journal trading dates"):
            reader.report("run", trading_dates=invalid)
    with pytest.raises(ValueError, match="No journal events"):
        reader.report("run", trading_dates=["2026-12-24"])
    assert reader.report("run", trading_date="2026-12-21", positions_cursor=-1)["positions"] == expected
    assert reader.report("run", positions_cursor=4)["positions"] is None
    assert reader.report("run", positions_cursor=3)["positions"] == expected
    monkeypatch.setattr(reader, "_positions", lambda *_args: pytest.fail("Cached positions must not be queried"))
    assert reader.report("run", trading_date="2026-12-21", positions_cursor=4)["positions"] is None
    with pytest.raises(ValueError, match="Invalid positions cursor"):
        reader.report("run", positions_cursor=-2)


def test_journal_cli_reads_without_running_a_server(tmp_path):
    journal = _journal(tmp_path)
    child = subprocess.run(
        [sys.executable, "-m", "history_option_data.storage.strategy_engine", "journal",
         "--journal", str(journal.path), "--run-id", "run", "--limit", "1"],
        capture_output=True, text=True, timeout=15,
    )
    assert child.returncode == 0, child.stderr
    report = json.loads(child.stdout)
    assert report["run"]["cursor"] == 1
    assert len(report["decisions"]) == 1
