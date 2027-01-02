import sqlite3
from collections import Counter
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from history_option_data.storage.download_queue import DownloadQueue, validate_request


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("Timed out waiting for queue")


def state(queue, job_id):
    return next(job for job in queue.jobs() if job["id"] == job_id)


@pytest.mark.parametrize("action", ["pause", "terminate"])
def test_call_report_rejects_a_job_stopped_before_admission(tmp_path, action):
    from history_option_data.storage.download_queue import DownloadInterrupted

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        job_id = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job_id,))
        queue.control(job_id, action)
        with pytest.raises(DownloadInterrupted):
            queue._report(job_id, "history", 1, call_date="2026-01-01")
        assert state(queue, job_id)["calls"] == 0
    finally:
        queue.close()


def test_retry_missing_greeks_setting_persists_with_queued_jobs(tmp_path):
    root = tmp_path / "store"
    queue = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        selected = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02", retry_missing_greeks=True,
                                 force_retry_missing_greeks=True)["id"]
        queue.control(selected, "pause")
        default = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
    finally:
        queue.close()
    reopened = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        assert state(reopened, selected)["retry_missing_greeks"] == 1
        assert state(reopened, selected)["force_retry_missing_greeks"] == 1
        assert reopened.control(selected, "resume")["force_retry_missing_greeks"] == 1
        assert state(reopened, default)["retry_missing_greeks"] == 0
        assert state(reopened, default)["force_retry_missing_greeks"] == 0
    finally:
        reopened.close()


def test_retry_details_are_persisted_updated_and_paginated(tmp_path):
    root = tmp_path / "store"
    queue = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
        entries = [{"expiry": "2020-01-02", "contract": f"CONTRACT-{i:03}", "reason": "Missing values",
                    "fields": "delta", "suspected": 1, "examples": "2020-01-01T09:15",
                    "reference": "saved underlying", "state": "pending"} for i in range(101)]
        queue._report(job, "contract candles", 0, {"retry_details": entries})
        queue._report(job, "contract candles", 0, {"retry_details": [{**entries[0], "state": "retried"}]})
        assert queue.retry_details(job)["total"] == 101
        assert len(queue.retry_details(job)["rows"]) == 100
        assert queue.retry_details(job)["rows"][0]["state"] == "retried"
        assert queue.retry_details(job, 100)["rows"][0]["contract"] == "CONTRACT-100"
        assert queue.retry_details(job, sort="contract", order="desc")["rows"][0]["contract"] == "CONTRACT-100"
        assert "CONTRACT-100" in queue.retry_details(job, distinct="contract")["values"]
        assert queue.retry_details(job, selected={"contract": ["CONTRACT-100"]})["total"] == 1
        assert queue.retry_details(job, selected={"contract": {"exclude": ["CONTRACT-100"]}})["total"] == 100
        assert queue.retry_details(job, selected={"suspected": ["1"]})["total"] == 101
        assert queue.retry_details(job, selected={"state": []})["total"] == 0
        assert queue.retry_details(job, distinct="state", selected={"contract": ["CONTRACT-000"]})["values"] == ["retried"]
        with pytest.raises(ValueError):
            queue.retry_details(job, sort="contract DESC; DROP TABLE jobs")
        with pytest.raises(ValueError):
            queue.retry_details(job, selected={"suspected": [1]})
        with pytest.raises(ValueError):
            queue.retry_details(job, limit=101)
        with pytest.raises(ValueError):
            queue.retry_details(999)
    finally:
        queue.close()
    reopened = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        assert reopened.retry_details(job)["rows"][0]["state"] == "retried"
        assert reopened.retry_details(job)["rows"][1]["state"] == "interrupted"
    finally:
        reopened.close()


def test_retry_failed_snapshots_only_unresolved_contracts_and_survives_restart(tmp_path):
    root, underlying = tmp_path / "store", tmp_path / "underlying"
    queue = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    expiry = "2020-01-02"
    try:
        parent = queue.enqueue("NIFTY", "2020-01-01", expiry, True, True)["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (parent,))
        details = [{"expiry": expiry, "contract": contract, "reason": "test", "fields": "",
                    "suspected": 0, "examples": "", "reference": "not checked", "state": status}
                   for contract, status in [("FAILED", "failed"), ("RECOVERED", "retried"), ("EMPTY", "no data")]]
        queue._report(parent, "contract candles", 0, {"retry_details": details})
        for count, (contract, status) in enumerate(
                [("FAILED", "failed"), ("RECOVERED", "failed"), ("RECOVERED", "success")], 1):
            event = {"expiry": expiry, "contract": contract, "event_time": "2026-01-02T09:00:00+05:30",
                     "api": "history", "range_from": "2020-01-01", "range_to": expiry}
            event_id = queue._report(parent, "contract candles", count, {"contract_event_start": event}, "2026-01-02")
            queue._report(parent, "contract candles", count, {"contract_event_finish": {
                "id": event_id, "status": status, "code": "", "reason": "",
            }})
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='failed' WHERE id=?", (parent,))
        assert state(queue, parent)["failed_contract_calls"] == 2
        assert state(queue, parent)["unresolved_contracts"] == 1
        child = queue.retry_failed(parent)
        assert child["retry_parent_id"] == parent
        assert queue.retry_failed(parent)["id"] == child["id"]
        normal = queue.enqueue("NIFTY", "2020-01-01", expiry, True, True)
        assert normal["id"] != child["id"]
        queue.control(normal["id"], "terminate")
    finally:
        queue.close()

    seen = []

    def runner(job, _store, _underlying, check, report):
        check()
        seen.extend(job["retry_targets"])
        report("contract candles", 0, {"retry_details": [{**details[0], "state": "retried"}]})

    reopened = DownloadQueue(root, underlying, runner)
    try:
        wait_for(lambda: state(reopened, child["id"])["state"] == "completed")
        assert seen == [(expiry, "FAILED")]
        assert state(reopened, parent)["unresolved_contracts"] == 0
        assert reopened.retry_details(parent)["rows"][1]["state"] == "failed"
        with pytest.raises(ValueError, match="No unresolved failed contracts"):
            reopened.retry_failed(parent)
    finally:
        reopened.close()


def test_retry_failure_stays_retryable_and_success_propagates_through_lineage(tmp_path):
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        parent = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        detail = {"expiry": "2020-01-02", "contract": "FAILED", "reason": "test", "fields": "",
                  "suspected": 0, "examples": "", "reference": "not checked", "state": "failed"}
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (parent,))
        queue._report(parent, "contract candles", 0, {"retry_details": [detail]})
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='failed' WHERE id=?", (parent,))
        child = queue.retry_failed(parent)["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='failed' WHERE id=?", (child,))
        grandchild = queue.retry_failed(child)["id"]
        with pytest.raises(ValueError, match="already active"):
            queue.retry_failed(parent)
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (grandchild,))
        queue._report(grandchild, "contract candles", 0, {"retry_details": [{**detail, "state": "retried"}]})
        assert state(queue, child)["unresolved_contracts"] == 0
        assert state(queue, parent)["unresolved_contracts"] == 0
        assert queue.retry_details(parent)["rows"][0]["state"] == "failed"
    finally:
        queue.close()


def test_retry_includes_interrupted_contract_only_when_its_latest_call_failed(tmp_path):
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        parent = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        details = [{"expiry": "2020-01-02", "contract": contract, "reason": "test", "fields": "",
                    "suspected": 0, "examples": "", "reference": "not checked", "state": "interrupted"}
                   for contract in ("FAILED", "RECOVERED", "UNKNOWN")]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (parent,))
        queue._report(parent, "contract candles", 0, {"retry_details": details})
        for count, (contract, status) in enumerate(
                [("FAILED", "failed"), ("RECOVERED", "failed"), ("RECOVERED", "success")], 1):
            event = {"expiry": "2020-01-02", "contract": contract, "event_time": "2026-01-02T09:00:00+05:30",
                     "api": "history", "range_from": "2020-01-01", "range_to": "2020-01-02"}
            event_id = queue._report(parent, "contract candles", count, {"contract_event_start": event}, "2026-01-02")
            queue._report(parent, "contract candles", count, {"contract_event_finish": {
                "id": event_id, "status": status, "code": "", "reason": "",
            }})
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='failed' WHERE id=?", (parent,))
        assert state(queue, parent)["unresolved_contracts"] == 1
        child = queue.retry_failed(parent)
        assert state(queue, child["id"])["unresolved_contracts"] == 1
        with queue._guard:
            assert queue._unresolved_targets(queue._db.execute(
                "SELECT * FROM jobs WHERE id=?", (child["id"],)).fetchone()) == [("2020-01-02", "FAILED")]
    finally:
        queue.close()


def test_retry_success_resolves_the_same_contract_in_a_previous_sibling_job(tmp_path):
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        parent = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        detail = {"expiry": "2020-01-02", "contract": "FAILED", "reason": "test", "fields": "",
                  "suspected": 0, "examples": "", "reference": "not checked", "state": "failed"}
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (parent,))
        queue._report(parent, "contract candles", 0, {"retry_details": [detail]})
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='failed' WHERE id=?", (parent,))
        first = queue.retry_failed(parent)["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='failed' WHERE id=?", (first,))
        second = queue.retry_failed(parent)["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (second,))
        queue._report(second, "contract candles", 0, {"retry_details": [{**detail, "state": "retried"}]})
        assert state(queue, first)["unresolved_contracts"] == 0
        assert state(queue, parent)["unresolved_contracts"] == 0
    finally:
        queue.close()


def test_retry_job_cannot_complete_without_recording_its_targets(tmp_path):
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        parent = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (parent,))
        queue._report(parent, "contract candles", 0, {"retry_details": [
            {"expiry": "2020-01-02", "contract": "FAILED", "reason": "test", "fields": "",
             "suspected": 0, "examples": "", "reference": "not checked", "state": "failed"}]})
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='failed' WHERE id=?", (parent,))
        child = queue.retry_failed(parent)
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (child["id"],))
        queue._run_job(child)
        assert state(queue, child["id"])["state"] == "failed"
        assert state(queue, child["id"])["unresolved_contracts"] == 1
    finally:
        queue.close()


def test_contract_events_are_persisted_filtered_and_sorted_across_pages(tmp_path):
    root = tmp_path / "store"
    queue = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
        entries = [{"expiry": "2020-01-02", "contract": f"CONTRACT-{i:03}", "reason": "Data available; skipped",
                    "fields": "", "suspected": 0, "examples": "", "reference": "not checked",
                    "state": "skipped", "skipped_at": f"2026-01-02T09:{i // 60:02}:{i % 60:02}+05:30"}
                   for i in range(101)]
        queue._report(job, "contract candles", 0, {"retry_details": entries})
        first = queue.contract_events(job, limit=100, sort="contract", order="desc")
        second = queue.contract_events(job, offset=100, sort="contract", order="desc")
        assert first["total"] == 101
        assert first["rows"][0]["contract"] == "CONTRACT-100"
        assert second["rows"][0]["contract"] == "CONTRACT-000"
        filtered = queue.contract_events(job, filters={"contract": "contract-05", "status": "skip"})
        assert filtered["total"] == 10
        assert all(row["action"] == "skip" and row["event_time"] for row in filtered["rows"])
        choices = queue.contract_events(job, distinct="contract")["values"]
        assert len(choices) == 101 and "CONTRACT-100" in choices
        selected = queue.contract_events(job, selected={"contract": ["CONTRACT-000", "CONTRACT-100"], "status": ["skipped"]})
        assert {row["contract"] for row in selected["rows"]} == {"CONTRACT-000", "CONTRACT-100"}
        excluded = queue.contract_events(job, selected={"contract": {"exclude": ["CONTRACT-000"]}})
        assert excluded["total"] == 100
        assert all(row["contract"] != "CONTRACT-000" for row in excluded["rows"])
        assert queue.contract_events(job, selected={"contract": []})["total"] == 0
        assert len(queue.contract_events(job, distinct="contract", selected={"contract": ["CONTRACT-000"]})["values"]) == 101
        with pytest.raises(ValueError):
            queue.contract_events(job, sort="id DESC; DROP TABLE jobs")
        with pytest.raises(ValueError):
            queue.contract_events(job, filters={"unknown": "x"})
        with pytest.raises(ValueError):
            queue.contract_events(job, selected={"contract": "invalid"})
        with pytest.raises(ValueError):
            queue.contract_events(job, distinct="id DESC; DROP TABLE jobs")
    finally:
        queue.close()
    reopened = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        assert reopened.contract_events(job)["total"] == 101
    finally:
        reopened.close()


def test_enqueue_is_idempotent_for_a_doubled_post_but_allows_resubmitting_a_finished_job(tmp_path):
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        first = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        # A doubled POST (same symbol/dates/retry flags) must return the job already queued, not a second row.
        resubmitted = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        assert resubmitted["id"] == first["id"]
        assert len(queue.jobs()) == 1

        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='completed' WHERE id=?", (first["id"],))
        # Once the earlier job has finished, the same request is a legitimate new run, not a duplicate.
        rerun = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        assert rerun["id"] != first["id"]
        assert len(queue.jobs()) == 2
    finally:
        queue.close()


@pytest.mark.parametrize("job_state", ["paused", "pause_requested", "terminate_requested"])
def test_duplicate_enqueue_returns_existing_job_state(tmp_path, job_state):
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        if job_state != "paused":
            with queue._guard, queue._db:
                queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job["id"],))
        queue.control(job["id"], "terminate" if job_state == "terminate_requested" else "pause")
        duplicate = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        assert duplicate["id"] == job["id"]
        assert duplicate["state"] == job_state
        assert len(queue.jobs()) == 1
    finally:
        queue.close()


def test_existing_queue_gains_retry_option_without_changing_old_jobs(tmp_path):
    root = tmp_path / "store"
    root.mkdir()
    with sqlite3.connect(root / ".download_queue.sqlite3") as db:
        db.execute("""CREATE TABLE jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
            underlying TEXT NOT NULL, state TEXT NOT NULL, phase TEXT NOT NULL DEFAULT '',
            calls INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.execute("INSERT INTO jobs (symbol,start,end,underlying,state,calls) VALUES (?,?,?,?,?,?)",
                   ("NIFTY", "2020-01-01", "2020-01-02", str((tmp_path / "underlying").resolve()), "paused", 7))
    queue = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        assert queue.jobs()[0]["retry_missing_greeks"] == 0
        assert queue.jobs()[0]["force_retry_missing_greeks"] == 0
        assert queue.jobs()[0]["state"] == "paused"
        assert queue.jobs()[0]["daily_calls"] == []
        assert queue.jobs()[0]["unknown_date_calls"] == 7
    finally:
        queue.close()


def test_local_download_passes_retry_option_to_fetcher(tmp_path, monkeypatch):
    from local_runner import option_download, run_local

    configurations = []

    class Fetcher:
        def __init__(self, *args, **kwargs):
            pass

        def get_option_chain_data(self, config):
            configurations.append(config)
            return type("Result", (), {"ok": True})()

    class Auth:
        def get_fyers_client(self):
            return object()

    monkeypatch.setattr(run_local, "_init_local_env", lambda **kwargs: None)
    monkeypatch.setattr(run_local, "BrokerAuth", Auth)
    monkeypatch.setattr(option_download, "HistoryOptionDataFetcher", Fetcher)
    defaults = option_download.load_download_settings()
    monkeypatch.setattr(option_download, "load_download_settings",
                        lambda: {**defaults, "contract_history_days": 42, "retry_missing_greeks": False})
    monkeypatch.setattr(option_download, "load_settings", lambda: {
        "parallel_calls": 4, "max_calls_per_second": 10, "max_calls_per_minute": 500, "max_in_flight": 20,
    })
    option_download.run_download(
        {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02",
         "retry_missing_greeks": 1, "force_retry_missing_greeks": 1},
        tmp_path / "store", tmp_path / "underlying", lambda: None, lambda *args: None,
    )
    assert configurations[0].retry_missing_greeks is True
    assert configurations[0].force_retry_missing_greeks is True
    assert configurations[0].contract_history_days == 42
    assert (configurations[0].parallel_calls, configurations[0].max_calls_per_second,
            configurations[0].max_calls_per_minute) == (20, 10, 500)


def test_local_download_passes_persisted_retry_targets_to_fetcher(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from local_runner import option_download

    seen = []

    class Auth:
        def get_fyers_client(self):
            return SimpleNamespace()

    class Fetcher:
        def __init__(self, client, **kwargs):
            pass

        def get_option_chain_data(self, config, *, retry_targets):
            seen.append(retry_targets)
            return SimpleNamespace(ok=True)

    _patch_local_download(monkeypatch, Auth, Fetcher)
    option_download.run_download(
        {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02",
         "retry_targets": [("2020-01-02", "FIRST"), ("2020-01-02", "SECOND"), ("2020-01-09", "THIRD")]},
        tmp_path / "store", tmp_path / "underlying", lambda: None, lambda *args: None,
    )
    assert seen == [{"2020-01-02": {"FIRST", "SECOND"}, "2020-01-09": {"THIRD"}}]


@pytest.mark.parametrize("symbol", ["INDIAVIX", "NSE:INDIAVIX-INDEX"])
def test_india_vix_download_saves_index_history_without_option_discovery(tmp_path, monkeypatch, symbol):
    import pandas as pd
    import brokers.broker_data_manager as bdm
    from history_option_data.storage.catalog import index_history_availability
    from local_runner import option_download, run_local

    calls = []

    class Manager:
        def get_historical_data(self, instrument, interval, otype, first, last):
            calls.append((instrument.symbol, interval, first, last))
            timestamp = int(pd.Timestamp("2020-01-02 09:15", tz="Asia/Kolkata").timestamp())
            return {"s": "ok", "candles": [[timestamp, 12, 13, 11, 12, 0]]}

    monkeypatch.setattr(run_local, "_init_local_env", lambda **kwargs: None)
    monkeypatch.setattr(bdm.DhanSecurityMaster, "get_security_id", lambda *args: None)
    monkeypatch.setattr(option_download, "FyersDataManager", Manager)
    monkeypatch.setattr(bdm.PreferredBrokers, "managers", lambda: pytest.fail("Index history must use Fyers only"))
    monkeypatch.setattr(option_download, "HistoryOptionDataFetcher", lambda *args, **kwargs: pytest.fail(
        "Index history must not construct the option fetcher"))
    stages = []
    option_download.run_download(
        {"symbol": symbol, "start": "2020-01-02", "end": "2020-01-02"},
        tmp_path / "store", tmp_path / "underlying", lambda: None, lambda *args: stages.append(args),
    )
    assert calls == [("NSE:INDIAVIX-INDEX", "1", "2020-01-02", "2020-01-02")]
    assert stages == [("Index candles", 0)]
    assert index_history_availability(tmp_path / "underlying", "NSE:INDIAVIX-INDEX", "2020-01-02", "2020-01-02") == [
        {"day": "2020-01-02", "underlying": True}]


def test_india_vix_history_failure_is_reported(tmp_path, monkeypatch):
    from local_runner import option_download, run_local

    class Source:
        def __init__(self, path, check, *, managers):
            pass

        def sync_range(self, symbols, start, end):
            return list(symbols)

    monkeypatch.setattr(run_local, "_init_local_env", lambda **kwargs: None)
    monkeypatch.setattr(run_local, "LocalCandleHistory", Source)
    with pytest.raises(RuntimeError, match="Index candle download failed for INDIAVIX"):
        option_download.run_download(
            {"symbol": "NSE:INDIAVIX-INDEX", "start": "2020-01-02", "end": "2020-01-02"},
            tmp_path / "store", tmp_path / "underlying", lambda: None, lambda *args: None,
        )


def test_india_vix_preserves_saved_chunks_when_later_history_fails(tmp_path, monkeypatch):
    import pandas as pd
    import brokers.broker_data_manager as bdm
    from history_option_data.storage.catalog import index_history_availability
    from local_runner import option_download, run_local

    calls = []

    class Manager:
        def get_historical_data(self, instrument, interval, otype, first, last):
            calls.append((first, last))
            if len(calls) == 1:
                timestamp = int(pd.Timestamp("2020-01-02 09:15", tz="Asia/Kolkata").timestamp())
                return {"s": "ok", "candles": [[timestamp, 12, 13, 11, 12, 0]]}
            return {"s": "error", "message": "History request failed"}

    monkeypatch.setattr(run_local, "_init_local_env", lambda **kwargs: None)
    monkeypatch.setattr(bdm.DhanSecurityMaster, "get_security_id", lambda *args: None)
    monkeypatch.setattr(option_download, "FyersDataManager", Manager)
    with pytest.raises(RuntimeError, match="Index candle download failed"):
        option_download.run_download(
            {"symbol": "NSE:INDIAVIX-INDEX", "start": "2020-01-02", "end": "2020-04-13"},
            tmp_path / "store", tmp_path / "underlying", lambda: None, lambda *args: None,
        )
    assert len(calls) == 2
    assert index_history_availability(tmp_path / "underlying", "NSE:INDIAVIX-INDEX", "2020-01-02", "2020-01-02") == [
        {"day": "2020-01-02", "underlying": True}]


def test_india_vix_history_honors_queue_interruption(tmp_path, monkeypatch):
    from history_option_data.storage.download_queue import DownloadInterrupted
    from local_runner import option_download, run_local

    class Source:
        def __init__(self, path, check, *, managers):
            self.check = check

        def sync_range(self, symbols, start, end):
            self.check()

    checks = 0

    def check():
        nonlocal checks
        checks += 1
        if checks == 3:
            raise DownloadInterrupted()

    monkeypatch.setattr(run_local, "_init_local_env", lambda **kwargs: None)
    monkeypatch.setattr(run_local, "LocalCandleHistory", Source)
    with pytest.raises(DownloadInterrupted):
        option_download.run_download(
            {"symbol": "INDIAVIX", "start": "2020-01-02", "end": "2020-01-02"},
            tmp_path / "store", tmp_path / "underlying", check, lambda *args: None,
        )


def _patch_local_download(monkeypatch, auth, fetcher, **settings):
    from local_runner import option_download, run_local

    monkeypatch.setattr(run_local, "_init_local_env", lambda **kwargs: None)
    monkeypatch.setattr(run_local, "BrokerAuth", auth)
    monkeypatch.setattr(option_download, "HistoryOptionDataFetcher", fetcher)
    monkeypatch.setattr(option_download, "load_settings", lambda: {
        "parallel_calls": 1, "max_calls_per_second": 1, "max_calls_per_minute": 200, "max_in_flight": 20, **settings,
    })


@pytest.mark.parametrize("greek_status", ["", "Greeks not available (contract download)"])
def test_local_download_records_each_contract_attempt_and_skipped_data(tmp_path, monkeypatch, greek_status):
    from types import SimpleNamespace

    from local_runner import option_download

    class Auth:
        def get_fyers_client(self):
            responses = iter([{"s": "error", "code": -360, "message": "rate limited"},
                              {"s": "ok", "candles": [[1]]}])
            return SimpleNamespace(fno_historical_data=lambda data: next(responses))

    class Fetcher:
        def __init__(self, client, **kwargs):
            self.client = client
            self.on_retry = kwargs["on_retry"]
            self.on_save_check = kwargs["on_save_check"]

        def get_option_chain_data(self, config):
            self.on_retry("NIFTY", [
                {"expiry": "2020-01-02", "contract": "NSE:TESTCE", "reason": "Missing values",
                 "fields": "delta", "suspected": 0, "examples": "", "reference": "not checked", "state": "pending"},
                {"expiry": "2020-01-02", "contract": "NSE:SAVEDCE", "reason": "Data available; skipped",
                 "fields": "", "suspected": 0, "examples": "", "reference": "not checked", "state": "skipped",
                 "skipped_at": "2026-01-02T09:00:00+05:30"},
            ])
            request = {"symbol": "NSE:TESTCE", "range_from": "2020-01-01", "range_to": "2020-01-02"}
            self.client.fno_historical_data(request)
            self.client.fno_historical_data(request)
            self.on_save_check("NIFTY", "2020-01-02", "NSE:TESTCE", "saved", greek_status)
            return SimpleNamespace(ok=True)

    _patch_local_download(monkeypatch, Auth, Fetcher)
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
        option_download.run_download(
            {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02"},
            tmp_path / "store", tmp_path / "underlying", lambda: None,
            lambda phase, calls, detail=None, call_date=None: queue._report(job, phase, calls, detail, call_date),
        )
        events = queue.contract_events(job, sort="event_time", order="asc")["rows"]
        skipped = [event for event in events if event["action"] == "skip"]
        attempts = sorted((event for event in events if event["action"] == "call"), key=lambda event: event["id"])
        assert len(skipped) == 1 and skipped[0]["event_time"] == "2026-01-02T09:00:00+05:30"
        assert [(event["status"], event["code"]) for event in attempts] == [("failed", "-360"), ("success", "")]
        result = f"saved: {greek_status}" if greek_status else "saved"
        assert [event["save_check"] for event in attempts] == ["not checked", result]
        assert skipped[0]["save_check"] == "not applicable"
        assert all(event["api"] == "fno_historical_data" and event["range_from"] == "2020-01-01"
                   and event["range_to"] == "2020-01-02" and event["event_time"].endswith("+05:30")
                   for event in attempts)
        assert state(queue, job)["calls"] == 2
    finally:
        queue.close()


def test_local_download_records_discovery_call_failures_and_recovery(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from local_runner import option_download

    class Auth:
        def get_fyers_client(self):
            replies = iter([{"s": "error", "code": 502}, {"s": "ok", "data": {}}])
            return SimpleNamespace(expiry_dates=lambda data: next(replies))

    class Fetcher:
        def __init__(self, client, **kwargs):
            self.client = client

        def get_option_chain_data(self, config):
            self.client.expiry_dates({"range_from": "2020-01-01", "range_to": "2020-01-02"})
            self.client.expiry_dates({"range_from": "2020-01-01", "range_to": "2020-01-02"})
            return SimpleNamespace(ok=True)

    _patch_local_download(monkeypatch, Auth, Fetcher)
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
        option_download.run_download(
            {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02"},
            tmp_path / "store", tmp_path / "underlying", lambda: None,
            lambda phase, calls, detail=None, call_date=None: queue._report(job, phase, calls, detail, call_date),
        )
        events = sorted(queue.contract_events(job)["rows"], key=lambda row: row["id"])
        assert [(event["api"], event["status"], event["save_check"]) for event in events] == [
            ("expiry_dates", "failed", "not applicable"), ("expiry_dates", "success", "not applicable")]
        assert state(queue, job)["failed_api_calls"] == 1
        assert state(queue, job)["failed_contract_calls"] == 0
        assert state(queue, job)["unrecorded_option_calls"] == 0
    finally:
        queue.close()


def test_contract_save_check_can_finish_after_pause_and_survives_restart(tmp_path):
    root = tmp_path / "store"
    underlying = tmp_path / "underlying"
    queue = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
        event = {"expiry": "2020-01-02", "contract": "TESTCE", "event_time": "2026-01-02T09:00:00+05:30",
                 "api": "history", "range_from": "2020-01-01", "range_to": "2020-01-02"}
        event_id = queue._report(job, "contract candles", 1, {"contract_event_start": event}, "2026-01-02")
        queue.control(job, "pause")
        queue._report(job, "contract candles", 1, {"contract_event_finish": {
            "id": event_id, "status": "success", "code": "", "reason": ""}})
        queue._report(job, "contract candles", 1, {"contract_save_check": {
            "expiry": event["expiry"], "contract": event["contract"], "status": "saved",
            "reason": "Greeks not available (contract download)"}})
        assert queue.contract_events(job, filters={"save_check": "Greeks not available"})["total"] == 1
    finally:
        queue.close()
    reopened = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    try:
        assert reopened.contract_events(job)["rows"][0]["save_check"] == (
            "saved: Greeks not available (contract download)")
    finally:
        reopened.close()


def test_saved_active_chunk_stays_verified_when_later_chunk_fails(tmp_path):
    from history_option_data import HistoryOptionDataConfig, OptionDataStore
    from history_option_data.steps.contract_candles_step import ContractCandlesStep

    root, underlying = tmp_path / "store", tmp_path / "underlying"
    expiry, contract, symbol = "2026-12-20", "NSE:TESTCE", "NSE:NIFTY50-INDEX"
    queue = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    try:
        job_id = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job_id,))

        class Source:
            calls = 0

            def history(self, request):
                self.calls += 1
                event = {"expiry": expiry, "contract": contract, "event_time": "2026-12-01T09:00:00+05:30",
                         "api": "history", "range_from": request["range_from"], "range_to": request["range_to"]}
                event_id = queue._report(job_id, "contract candles", self.calls, {"contract_event_start": event},
                                         "2026-12-01")
                status = "success" if self.calls == 1 else "failed"
                queue._report(job_id, "contract candles", self.calls, {"contract_event_finish": {
                    "id": event_id, "status": status, "code": "", "reason": "",
                }})
                return ({"s": "ok", "candles": [[1796096700, 10.5, 11, 10, 10.75, 5, 100]]}
                        if self.calls == 1 else {"s": "error"})

        config = HistoryOptionDataConfig(symbols=(symbol,), output_dir=str(root), latest_expiries=None,
                                         from_month=None, to_month=None, retry_missing_greeks=False,
                                         force_retry_missing_greeks=False)
        source = Source()
        step = ContractCandlesStep(
            source, OptionDataStore(root), config, today=date(2026, 12, 14),
            on_save_check=lambda _, exp, name, status, reason: queue._report(
                job_id, "contract candles", source.calls, {"contract_save_check": {
                    "expiry": exp, "contract": name, "status": status, "reason": reason,
                }}),
        )
        assert step._download_and_check(symbol, expiry, contract, "2026-08-01", "2026-12-02")[1] is None
    finally:
        queue.close()
    reopened = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    try:
        events = sorted(reopened.contract_events(job_id)["rows"], key=lambda row: row["id"])
        assert [(event["status"], event["save_check"]) for event in events] == [
            ("success", "saved: Greeks not available (contract download)"), ("failed", "not checked"),
        ]
    finally:
        reopened.close()


def test_unfinished_contract_attempt_is_marked_interrupted_after_restart(tmp_path):
    root, underlying = tmp_path / "store", tmp_path / "underlying"
    queue = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
        queue._report(job, "contract candles", 1, {"contract_event_start": {
            "expiry": "2020-01-02", "contract": "TESTCE", "event_time": "2026-01-02T09:00:00+05:30",
            "api": "history", "range_from": "2020-01-01", "range_to": "2020-01-02"}}, "2026-01-02")
    finally:
        queue.close()
    reopened = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    try:
        event = reopened.contract_events(job)["rows"][0]
        assert (event["status"], event["save_check"]) == ("interrupted", "not checked")
    finally:
        reopened.close()


def test_contract_broker_exception_records_failed_attempt(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from local_runner import option_download

    class Auth:
        def get_fyers_client(self):
            def fail(data):
                raise OSError("network failure")
            return SimpleNamespace(history=fail)

    class Fetcher:
        def __init__(self, client, **kwargs):
            self.client = client
            self.on_retry = kwargs["on_retry"]

        def get_option_chain_data(self, config):
            self.on_retry("NIFTY", [{"expiry": "2020-01-02", "contract": "TESTCE", "reason": "No saved file",
                                      "fields": "", "suspected": 0, "examples": "", "reference": "not checked",
                                      "state": "pending"}])
            with pytest.raises(OSError):
                self.client.history({"symbol": "TESTCE"})
            return SimpleNamespace(ok=True)

    _patch_local_download(monkeypatch, Auth, Fetcher)
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
        option_download.run_download(
            {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02"},
            tmp_path / "store", tmp_path / "underlying", lambda: None,
            lambda phase, calls, detail=None, call_date=None: queue._report(job, phase, calls, detail, call_date),
        )
        event = queue.contract_events(job)["rows"][0]
        assert (event["status"], event["reason"], event["save_check"]) == ("failed", "OSError", "not checked")
    finally:
        queue.close()


def _used_one_second_limiter(tmp_path):
    from brokers.fyers_rate_limit import SharedCallRateLimiter

    (tmp_path / "download-config.json").write_text('{"max_calls_per_second": 1}', encoding="utf-8")
    now = [0.0]
    limiter = SharedCallRateLimiter(tmp_path, lambda: now[0], lambda seconds: now.__setitem__(0, now[0] + seconds))
    limiter.acquire()
    return limiter, now


def test_local_download_can_interrupt_authentication_rate_wait(tmp_path, monkeypatch):
    from history_option_data.storage.download_queue import DownloadInterrupted
    from local_runner import option_download

    limiter, now = _used_one_second_limiter(tmp_path)
    checks = []

    class Auth:
        def get_fyers_client(self):
            limiter.acquire()
            return object()

    class Fetcher:
        def __init__(self, *args, **kwargs):
            pass

        def get_option_chain_data(self, config):
            return type("Result", (), {"ok": True})()

    def check():
        checks.append(True)
        if len(checks) == 4:
            raise DownloadInterrupted()

    _patch_local_download(monkeypatch, Auth, Fetcher)
    with pytest.raises(DownloadInterrupted):
        option_download.run_download(
            {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02"},
            tmp_path / "store", tmp_path / "underlying", check, lambda *args: None,
        )
    assert now[0] == 0.25


@pytest.mark.parametrize("cancel_wait", [False, True])
def test_local_download_records_calls_only_after_shared_wait(tmp_path, monkeypatch, cancel_wait):
    from types import SimpleNamespace

    from brokers.fyers_rate_limit import SharedFyersClient
    from history_option_data.storage.download_queue import DownloadInterrupted
    from local_runner import option_download

    limiter, now = _used_one_second_limiter(tmp_path)
    checks, reports, broker_calls = [], [], []
    client = SharedFyersClient(SimpleNamespace(
        expiry_dates=lambda data: broker_calls.append(now[0]) or {"s": "ok"},
    ), limiter)

    class Auth:
        def get_fyers_client(self):
            return client

    class Fetcher:
        def __init__(self, wrapped, **kwargs):
            self.client = wrapped

        def get_option_chain_data(self, config):
            self.client.expiry_dates({})
            return SimpleNamespace(ok=True)

    def check():
        checks.append(True)
        if cancel_wait and len(checks) == 5:
            raise DownloadInterrupted()

    _patch_local_download(monkeypatch, Auth, Fetcher)
    monkeypatch.setattr(option_download, "_broker_call_date", lambda: "2026-01-02" if now[0] >= 1 else "2026-01-01")

    def report(phase, calls, detail=None, call_date=None):
        if call_date:
            reports.append((calls, call_date))
            return calls

    def run():
        option_download.run_download(
            {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02", "calls": 3},
            tmp_path / "store", tmp_path / "underlying", check, report,
        )

    if cancel_wait:
        with pytest.raises(DownloadInterrupted):
            run()
        assert reports == []
        assert broker_calls == []
    else:
        run()
        assert reports == [(4, "2026-01-02")]
        assert broker_calls == [1.0]


def test_local_download_counts_parallel_failed_attempts_and_retries(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from brokers.fyers_rate_limit import SharedCallRateLimiter, SharedFyersClient
    from local_runner import option_download

    (tmp_path / "download-config.json").write_text(
        '{"max_calls_per_second": 20, "max_calls_per_minute": 20}', encoding="utf-8",
    )
    attempts, reports = [], []

    def history(data):
        attempts.append((data["id"], data.get("retry", False)))
        if data["id"] == 0 and not data.get("retry"):
            raise OSError("broker unavailable")
        return {"s": "ok"}

    client = SharedFyersClient(SimpleNamespace(history=history), SharedCallRateLimiter(tmp_path))

    class Auth:
        def get_fyers_client(self):
            return client

    class Fetcher:
        def __init__(self, wrapped, **kwargs):
            self.client = wrapped

        def get_option_chain_data(self, config):
            def download(index):
                try:
                    self.client.history({"id": index})
                except OSError:
                    self.client.history({"id": index, "retry": True})

            with ThreadPoolExecutor(max_workers=4) as executor:
                list(executor.map(download, range(8)))
            return SimpleNamespace(ok=True)

    _patch_local_download(
        monkeypatch, Auth, Fetcher, parallel_calls=4, max_calls_per_second=20, max_calls_per_minute=20,
    )
    monkeypatch.setattr(option_download, "_broker_call_date", lambda: "2026-01-02")

    def report(phase, calls, detail=None, call_date=None):
        if call_date:
            reports.append((calls, call_date))
            return calls

    option_download.run_download(
        {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02"},
        tmp_path / "store", tmp_path / "underlying", lambda: None, report,
    )
    assert reports == [(count, "2026-01-02") for count in range(1, 10)]
    assert sorted(attempts) == [(0, False), (0, True)] + [(index, False) for index in range(1, 8)]


@pytest.mark.parametrize(("action", "final_state"), [("pause", "paused"), ("terminate", "terminated")])
def test_daily_call_counts_persist_across_dates_and_interruption(tmp_path, action, final_state):
    root = tmp_path / "store"
    underlying = tmp_path / "underlying"
    queue = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    job_id = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
    try:
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running', calls=3 WHERE id=?", (job_id,))
        queue._report(job_id, "expiry dates", 4, call_date="2026-12-26")
        queue._report(job_id, "contract candles", 4)
        queue._report(job_id, "contract candles", 5, call_date="2026-12-26")
        with pytest.raises(ValueError, match="Invalid daily broker-call report"):
            queue._report(job_id, "contract candles", 7, call_date="2026-12-27")
        queue._report(job_id, "contract candles", 6, call_date="2026-12-27")
        queue.control(job_id, action)
        job = state(queue, job_id)
        assert job["calls"] == 6
        assert job["daily_calls"] == [{"day": "2026-12-26", "calls": 2}, {"day": "2026-12-27", "calls": 1}]
        assert job["unknown_date_calls"] == 3
        other_id = queue.enqueue("BANKNIFTY", "2020-01-01", "2020-01-02")["id"]
        with queue._guard, queue._db:
            queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (other_id,))
        queue._report(other_id, "expiry dates", 1, call_date="2026-12-26")
        assert state(queue, other_id)["daily_calls"] == [{"day": "2026-12-26", "calls": 1}]
    finally:
        queue.close()
    reopened = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    try:
        job = state(reopened, job_id)
        assert job["state"] == final_state
        assert job["daily_calls"] == [{"day": "2026-12-26", "calls": 2}, {"day": "2026-12-27", "calls": 1}]
        assert job["unknown_date_calls"] == 3
        assert state(reopened, other_id)["daily_calls"] == [{"day": "2026-12-26", "calls": 1}]
    finally:
        reopened.close()


@pytest.mark.parametrize(("utc_time", "expected"), [
    ("2026-12-26T18:29:00+00:00", "2026-12-26"),
    ("2026-12-26T18:30:00+00:00", "2026-12-27"),
])
def test_broker_call_date_uses_india_time(monkeypatch, utc_time, expected):
    from datetime import datetime
    from local_runner import option_download

    class Clock:
        @staticmethod
        def now(tz):
            return datetime.fromisoformat(utc_time).astimezone(tz)

    monkeypatch.setattr(option_download, "datetime", Clock)
    assert option_download._broker_call_date() == expected


def test_local_download_counts_failed_broker_attempts_on_their_execution_dates(tmp_path, monkeypatch):
    from local_runner import option_download, run_local

    class Client:
        def expiry_dates(self, data):
            return {"s": "ok"}

        def history(self, data):
            raise OSError("broker unavailable")

    class Fetcher:
        def __init__(self, client, **kwargs):
            self.client = client

        def get_option_chain_data(self, config):
            self.client.expiry_dates({})
            self.client.history({})

    class Auth:
        def get_fyers_client(self):
            return Client()

    days = iter(["2026-12-26", "2026-12-27"])
    reports = []
    monkeypatch.setattr(run_local, "_init_local_env", lambda **kwargs: None)
    monkeypatch.setattr(run_local, "BrokerAuth", Auth)
    monkeypatch.setattr(option_download, "HistoryOptionDataFetcher", Fetcher)
    monkeypatch.setattr(option_download, "_broker_call_date", lambda: next(days))

    def report(phase, calls, detail=None, call_date=None):
        if call_date:
            reports.append((calls, call_date))
            return calls

    with pytest.raises(OSError, match="broker unavailable"):
        option_download.run_download(
            {"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02", "calls": 3},
            tmp_path / "store", tmp_path / "underlying", lambda: None, report,
        )
    assert reports == [(4, "2026-12-26"), (5, "2026-12-27")]


@pytest.mark.parametrize("retry,force", [(False, True), (True, "true"), ("true", False)])
def test_invalid_greek_retry_options_are_rejected(tmp_path, retry, force):
    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        with pytest.raises(ValueError):
            queue.enqueue("NIFTY", "2020-01-01", "2020-01-02", retry, force)
        assert queue.jobs() == []
    finally:
        queue.close()


def test_pause_resume_and_terminate_preserve_queue_order_and_progress(tmp_path):
    started = []
    release = threading.Event()

    def runner(job, store, underlying, check, report):
        started.append(job["id"])
        report("contract candles", 3)
        while not release.wait(0.01):
            check()
        check()

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner)
    try:
        first = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        wait_for(lambda: state(queue, first)["calls"] == 3)
        second = queue.enqueue("SBIN", "2020-01-01", "2020-01-02")["id"]
        wait_for(lambda: state(queue, second)["state"] == "running" and state(queue, second)["calls"] == 3)
        queue.control(first, "pause")
        wait_for(lambda: state(queue, first)["state"] == "paused")
        queue.control(second, "terminate")
        wait_for(lambda: state(queue, second)["state"] == "terminated")
        queue.control(first, "resume")
        wait_for(lambda: state(queue, first)["state"] == "running")
        release.set()
        wait_for(lambda: state(queue, first)["state"] == "completed")
        assert started == [first, second, first]
        assert state(queue, second)["calls"] == 3
    finally:
        queue.close()


def test_retry_details_survive_pause_and_resume(tmp_path):
    release = threading.Event()
    detail = {"expiry": "2020-01-02", "contract": "TESTCE", "reason": "Missing values", "fields": "delta",
              "suspected": 0, "examples": "", "reference": "unavailable", "state": "pending"}

    def runner(job, store, underlying, check, report):
        report("contract candles", 0, {"retry_details": [detail]})
        while not release.wait(0.01):
            check()
        check()
        report("contract candles", 0, {"retry_details": [{**detail, "state": "retried"}]})

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner)
    try:
        job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        wait_for(lambda: bool(queue.retry_details(job)["rows"]))
        queue.control(job, "pause")
        wait_for(lambda: state(queue, job)["state"] == "paused")
        assert queue.retry_details(job)["rows"][0]["state"] == "interrupted"
        queue.control(job, "resume")
        wait_for(lambda: queue.retry_details(job)["rows"][0]["state"] == "pending")
        release.set()
        wait_for(lambda: state(queue, job)["state"] == "completed")
        assert queue.retry_details(job)["rows"][0]["state"] == "retried"
    finally:
        release.set()
        queue.close()


def test_configured_job_limit_keeps_other_symbols_queued(tmp_path, monkeypatch):
    from history_option_data.storage import download_queue

    defaults = download_queue.load_download_settings()
    monkeypatch.setattr(download_queue, "load_download_settings", lambda: {**defaults, "max_running_jobs": 1})
    release = threading.Event()
    second_started = threading.Event()

    def runner(job, store, underlying, check, report):
        if job["symbol"] == "SBIN":
            second_started.set()
        assert release.wait(5)

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner)
    try:
        first = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        wait_for(lambda: state(queue, first)["state"] == "running")
        second = queue.enqueue("SBIN", "2020-01-01", "2020-01-02")["id"]
        assert not second_started.wait(0.3)
        assert state(queue, second)["state"] == "queued"
        release.set()
        assert second_started.wait(5)
        wait_for(lambda: state(queue, second)["state"] == "completed")
    finally:
        release.set()
        queue.close()


def test_distinct_symbols_run_together_and_same_symbol_waits_for_safe_writes(tmp_path):
    release = threading.Event()

    def runner(job, store, underlying, check, report):
        while not release.wait(0.01):
            check()
        check()

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner)
    try:
        first = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        wait_for(lambda: state(queue, first)["state"] == "running")
        same = queue.enqueue("NIFTY50", "2020-01-03", "2020-01-04")["id"]
        other = queue.enqueue("SBIN", "2020-01-01", "2020-01-02")["id"]
        wait_for(lambda: state(queue, other)["state"] == "running")
        assert state(queue, first)["state"] == "running"
        assert state(queue, same)["state"] == "queued"
        queue.control(first, "pause")
        wait_for(lambda: state(queue, first)["state"] == "paused")
        wait_for(lambda: state(queue, same)["state"] == "running")
        assert state(queue, other)["state"] == "running"
        release.set()
        wait_for(lambda: state(queue, same)["state"] == "completed")
        wait_for(lambda: state(queue, other)["state"] == "completed")
    finally:
        release.set()
        queue.close()


def test_jobs_share_rate_limit_without_waiting_for_other_calls_to_finish(tmp_path):
    from brokers.fyers_rate_limit import SharedCallRateLimiter, SharedFyersClient, cancellation_check
    from types import SimpleNamespace

    rate_dir = tmp_path / "rate"
    rate_dir.mkdir()
    (rate_dir / "download-config.json").write_text(
        '{"max_calls_per_second": 1, "max_calls_per_minute": 200, "max_in_flight": 20}', encoding="utf-8",
    )
    release = threading.Event()
    both_entered = threading.Event()
    guard = threading.Lock()
    starts = []

    def history(data):
        with guard:
            starts.append(time.monotonic())
            if len(starts) == 2:
                both_entered.set()
        assert release.wait(5)

    client = SharedFyersClient(SimpleNamespace(history=history), SharedCallRateLimiter(rate_dir))

    def runner(job, store, underlying, check, report):
        with cancellation_check(check):
            client.history({})

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner)
    try:
        first = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        second = queue.enqueue("SBIN", "2020-01-01", "2020-01-02")["id"]
        assert both_entered.wait(5)
        assert starts[1] - starts[0] >= 0.95
        assert state(queue, first)["state"] == state(queue, second)["state"] == "running"
        release.set()
        wait_for(lambda: state(queue, first)["state"] == state(queue, second)["state"] == "completed")
    finally:
        release.set()
        queue.close()


def test_queue_exposes_current_expiry_progress_and_clears_it_after_pause(tmp_path):
    started = threading.Event()

    def runner(job, store, underlying, check, report):
        report("contract candles", 8, {"expiry": "2026-12-29", "processed": 3, "total": 10, "failed": 1})
        started.set()
        while True:
            time.sleep(0.01)
            check()

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner)
    try:
        job_id = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        assert started.wait(5)
        assert state(queue, job_id)["progress"] == {
            "expiry": "2026-12-29", "processed": 3, "total": 10, "failed": 1,
        }
        queue.control(job_id, "pause")
        wait_for(lambda: state(queue, job_id)["state"] == "paused")
        assert state(queue, job_id)["progress"] is None
    finally:
        queue.close()


def test_queue_tracks_all_planned_expiries_and_preserves_outcomes(tmp_path):
    ready, finish = threading.Event(), threading.Event()

    def runner(job, store, underlying, check, report):
        report("expiry dates", 1, {"expiries": [
            {"expiry": "2026-12-29", "state": "pending"},
            {"expiry": "2027-01-25", "state": "pending"},
            {"expiry": "2027-02-23", "state": "pending"},
        ]})
        report("contract candles", 2, {"expiry": "2026-12-29", "processed": 1, "total": 2, "failed": 0})
        ready.set()
        assert finish.wait(5)
        report("contract candles", 3, {"expiry": "2026-12-29", "processed": 2, "total": 2, "failed": 0})
        report("contract candles", 4, {"expiry": "2027-01-25", "processed": 1, "total": 1, "failed": 1})
        raise RuntimeError("Failed contract")

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner)
    try:
        job_id = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        assert ready.wait(5)
        expiries = state(queue, job_id)["expiries"]
        assert [(item["expiry"], item["state"]) for item in expiries] == [
            ("2026-12-29", "running"), ("2027-01-25", "pending"), ("2027-02-23", "pending"),
        ]
        finish.set()
        wait_for(lambda: state(queue, job_id)["state"] == "failed")
        expiries = state(queue, job_id)["expiries"]
        assert [item["state"] for item in expiries] == ["processed", "failed", "pending"]
        assert expiries[1]["failed"] == 1
    finally:
        finish.set()
        queue.close()
    reopened = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner, start_worker=False)
    try:
        assert [item["state"] for item in state(reopened, job_id)["expiries"]] == ["processed", "failed", "pending"]
    finally:
        reopened.close()


def test_expiry_plan_preserves_paused_and_unstarted_entries(tmp_path):
    ready = threading.Event()

    def runner(job, store, underlying, check, report):
        report("expiry dates", 1, {"expiries": [
            {"expiry": "2026-12-29", "state": "pending"}, {"expiry": "2027-01-25", "state": "pending"},
        ]})
        report("contract candles", 2, {"expiry": "2026-12-29", "processed": 1, "total": 3, "failed": 0})
        ready.set()
        while True:
            time.sleep(0.01)
            check()

    queue = DownloadQueue(tmp_path / "store", tmp_path / "underlying", runner)
    try:
        job_id = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
        assert ready.wait(5)
        queue.control(job_id, "pause")
        wait_for(lambda: state(queue, job_id)["state"] == "paused")
        assert [item["state"] for item in state(queue, job_id)["expiries"]] == ["paused", "pending"]
    finally:
        queue.close()


def test_restart_recovers_running_jobs_but_preserves_pause_and_termination(tmp_path):
    root = tmp_path / "store"
    queue = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    # Distinct date ranges so these 4 concurrently-active jobs are not collapsed by enqueue's duplicate guard.
    ids = [queue.enqueue("NIFTY", f"2020-01-0{i + 1}", f"2020-01-0{i + 1}")["id"] for i in range(4)]
    queue.control(ids[1], "pause")
    queue.control(ids[2], "terminate")
    queue.close()
    with sqlite3.connect(root / ".download_queue.sqlite3") as db:
        db.execute("UPDATE jobs SET state='running' WHERE id=?", (ids[0],))
        db.execute("UPDATE jobs SET state='pause_requested' WHERE id=?", (ids[3],))

    recovered = DownloadQueue(root, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        assert [state(recovered, job_id)["state"] for job_id in ids] == [
            "queued", "paused", "terminated", "paused",
        ]
    finally:
        recovered.close()


def test_abrupt_process_exit_releases_locks_and_recovers_running_job(tmp_path):
    root, underlying = tmp_path / "store", tmp_path / "underlying"
    script = """
import sys, time
from history_option_data.storage.download_queue import DownloadQueue
def runner(job, store, underlying, check, report):
    report("working", 1)
    while True:
        time.sleep(0.1)
q = DownloadQueue(sys.argv[1], sys.argv[2], runner)
q.enqueue("NIFTY", "2020-01-01", "2020-01-02")
print("ready", flush=True)
while True:
    time.sleep(1)
"""
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script, str(root), str(underlying)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "ready"

        def working():
            with sqlite3.connect(root / ".download_queue.sqlite3") as db:
                row = db.execute("SELECT state, phase FROM jobs").fetchone()
                return row == ("running", "working")

        wait_for(working)
    finally:
        process.terminate()
        process.communicate(timeout=10)

    finished = threading.Event()
    queue = DownloadQueue(root, underlying, lambda *args: finished.set())
    try:
        assert finished.wait(5)
        wait_for(lambda: queue.jobs()[0]["state"] == "completed")
    finally:
        queue.close()


def test_only_one_queue_can_own_a_store(tmp_path):
    queue = DownloadQueue(tmp_path, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        with pytest.raises(RuntimeError, match="Another download worker"):
            DownloadQueue(tmp_path, tmp_path / "other", lambda *args: None, start_worker=False)
    finally:
        queue.close()


def test_download_locks_stay_outside_results_and_use_resolved_directory_identity(tmp_path, monkeypatch):
    import tempfile
    from history_option_data.storage import download_queue

    local = tmp_path / "local-app-data"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(local))
    root, underlying = tmp_path / "results", tmp_path / "underlying"
    queue = DownloadQueue(root, underlying, lambda *args: None, start_worker=False)
    try:
        assert not (root / ".option-download.lock").exists()
        assert not (underlying / ".option-download.lock").exists()
        assert len(list(local.rglob("*.lock"))) == 2
        with pytest.raises(RuntimeError, match="Another download worker"):
            download_queue.acquire_download_locks(root / ".." / root.name)
        with download_queue.acquire_download_locks(tmp_path / "other"):
            pass
    finally:
        queue.close()
    with download_queue.acquire_download_locks(root, underlying):
        pass


def test_queues_cannot_write_the_same_underlying_directory(tmp_path):
    underlying = tmp_path / "underlying"
    queue = DownloadQueue(tmp_path / "first", underlying, lambda *args: None, start_worker=False)
    try:
        with pytest.raises(RuntimeError, match="Another download worker"):
            DownloadQueue(tmp_path / "second", underlying, lambda *args: None, start_worker=False)
    finally:
        queue.close()


def test_viewer_locks_block_local_runner_downloads_with_custom_paths(tmp_path, monkeypatch):
    from history_option_data import HistoryOptionDataConfig
    from local_runner import run_local

    store, underlying = tmp_path / "custom-store", tmp_path / "custom-underlying"
    downloads = run_local.LocalDownloads(paths=replace(run_local.PATHS, history_cache_dir=underlying))
    queue = DownloadQueue(store, underlying, lambda *args: None, start_worker=False)
    try:
        with pytest.raises(RuntimeError, match="Another download worker"):
            downloads.history(["NIFTY"], 1, str(underlying))
        with pytest.raises(RuntimeError, match="Another download worker"):
            downloads.option_chain_data(HistoryOptionDataConfig(
                symbols=("NIFTY",), output_dir=str(store), fetch_underlying=False,
            ))
        with pytest.raises(RuntimeError, match="Another download worker"):
            downloads.option_chain_data(HistoryOptionDataConfig(
                symbols=("NIFTY",), output_dir=str(tmp_path / "other-store"),
            ))
    finally:
        queue.close()


def test_local_history_locks_custom_cache_until_runner_exits(tmp_path, monkeypatch):
    from local_runner import run_local

    store, underlying = tmp_path / "store", tmp_path / "custom-underlying"

    class Source:
        def __init__(self, path):
            assert Path(path) == underlying

        def sync(self, symbols, years):
            with pytest.raises(RuntimeError, match="Another download worker"):
                DownloadQueue(store, underlying, lambda *args: None, start_worker=False)
            return []

    monkeypatch.setattr(run_local.request_logger, "count_requests", lambda path: Counter())
    downloads = run_local.LocalDownloads(candle_history_factory=Source)
    assert downloads.history(["NIFTY"], 1, str(underlying))
    queue = DownloadQueue(store, underlying, lambda *args: None, start_worker=False)
    queue.close()


@pytest.mark.parametrize("ok", [False, True])
def test_local_option_download_locks_custom_store_and_underlying(tmp_path, monkeypatch, ok):
    from types import SimpleNamespace
    from history_option_data import HistoryOptionDataConfig
    from local_runner import run_local

    store, underlying = tmp_path / "custom-store", tmp_path / "underlying"
    events = []
    monkeypatch.setattr(run_local.request_logger, "count_requests", lambda path: Counter())
    monkeypatch.setattr(run_local, "LotSizeStore", lambda path: SimpleNamespace(ensure=lambda symbol: True))
    downloads = run_local.LocalDownloads(
        paths=replace(run_local.PATHS, history_cache_dir=underlying),
        client_factory=object,
        candle_history_factory=lambda path: object(),
        show_report=lambda *args: events.append("report"),
    )

    class Fetcher:
        def __init__(self, *args, **kwargs):
            pass

        def get_option_chain_data(self, config):
            events.append("download")
            for other_store, other_underlying in ((store, tmp_path / "other"), (tmp_path / "other", underlying)):
                with pytest.raises(RuntimeError, match="Another download worker"):
                    DownloadQueue(other_store, other_underlying, lambda *args: None, start_worker=False)
            return SimpleNamespace(ok=ok)

    monkeypatch.setattr(run_local, "HistoryOptionDataFetcher", Fetcher)
    assert downloads.option_chain_data(HistoryOptionDataConfig(symbols=("NIFTY",), output_dir=str(store))) is ok
    assert events == ["report", "download", "report"]
    queue = DownloadQueue(store, underlying, lambda *args: None, start_worker=False)
    queue.close()


def test_local_option_download_default_report_uses_injected_paths(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pandas as pd
    from history_option_data import HistoryOptionDataConfig
    from local_runner import run_local

    custom = run_local.ResultsPaths.under(tmp_path / "custom")
    custom.root.mkdir()
    default = run_local.ResultsPaths.under(tmp_path / "default")
    default.root.mkdir()
    monkeypatch.setattr(run_local, "PATHS", default)
    seen = []

    def coverage(store, symbol):
        seen.append((store.root, symbol))
        return [{
            "symbol": symbol, "month": "2026-01", "history_source": "expired",
            "options": 1, "with_greeks": 0, "without_greeks": 1, "no_data": 0, "not_downloaded": 0,
        }]

    class Fetcher:
        def __init__(self, *args, **kwargs):
            pass

        def get_option_chain_data(self, config):
            return SimpleNamespace(ok=True)

    monkeypatch.setattr(run_local.reports.catalog, "greeks_coverage", coverage)
    monkeypatch.setattr(run_local, "HistoryOptionDataFetcher", Fetcher)
    monkeypatch.setattr(run_local, "LotSizeStore", lambda path: SimpleNamespace(ensure=lambda symbol: True))
    monkeypatch.setattr(run_local.request_logger, "count_requests", lambda path: Counter())
    downloads = run_local.LocalDownloads(paths=custom, client_factory=object, candle_history_factory=lambda path: object())

    assert downloads.option_chain_data(HistoryOptionDataConfig(
        symbols=("NIFTY",), output_dir=str(custom.option_data_dir), from_month="2026-01", to_month="2026-01",
    ))
    assert seen == [(custom.option_data_dir, "NSE:NIFTY50-INDEX")] * 2
    assert pd.read_csv(custom.greeks_report_file)["action"].tolist() == ["download"]
    assert not default.greeks_report_file.exists()


def test_local_option_download_keeps_module_report_callback(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from history_option_data import HistoryOptionDataConfig
    from local_runner import run_local

    calls = []

    class Fetcher:
        def __init__(self, *args, **kwargs):
            pass

        def get_option_chain_data(self, config):
            return SimpleNamespace(ok=True)

    paths = run_local.ResultsPaths.under(tmp_path)
    monkeypatch.setattr(run_local, "PATHS", paths)
    monkeypatch.setattr(run_local, "HistoryOptionDataFetcher", Fetcher)
    monkeypatch.setattr(run_local, "BrokerAuth", lambda: SimpleNamespace(get_fyers_client=object))
    monkeypatch.setattr(run_local, "LocalCandleHistory", lambda path: object())
    monkeypatch.setattr(run_local, "LotSizeStore", lambda path: SimpleNamespace(ensure=lambda symbol: True))
    monkeypatch.setattr(run_local.request_logger, "count_requests", lambda path: Counter())
    monkeypatch.setattr(run_local, "show_greeks_report", lambda *args: calls.append(args))

    assert run_local.download_option_chain_data(HistoryOptionDataConfig(
        symbols=("NIFTY",), output_dir=str(paths.option_data_dir), from_month="2026-01", to_month="2026-01",
    ))
    assert calls == [(("NIFTY",), "2026-01", "2026-01")] * 2


@pytest.fixture
def local_report_runner(tmp_path, monkeypatch):
    from local_runner import run_local

    monkeypatch.setattr(run_local, "PATHS", replace(
        run_local.PATHS,
        option_data_dir=tmp_path / "options",
        history_cache_dir=tmp_path / "underlying",
        catalog_file=tmp_path / "catalog.json",
        greeks_report_file=tmp_path / "greeks.csv",
    ))

    def unexpected_broker():
        pytest.fail("Saved-data reports must not authenticate with the broker")

    monkeypatch.setattr(run_local, "BrokerAuth", unexpected_broker)
    return run_local


def test_local_catalog_report_preserves_json_shape_and_configured_paths(local_report_runner, monkeypatch):
    import json

    runner = local_report_runner
    calls = []
    candles = {"first": "2026-01-01", "last": "2026-01-02", "days": 2, "months": 1, "rows": 750}
    dates = {"from": "2026-01-01", "to": "2026-12-31", "options": 3, "futures": 1}
    contracts = {"expiries_listed": 3, "history_complete": 1, "history_partial": 1, "history_missing": 1,
                 "contracts_ok": 2, "contracts_no_data": 1, "contracts_total": 4}

    def candle_coverage(path, symbol):
        calls.append(("candles", path, symbol))
        return candles

    def expiry_coverage(store, symbol):
        calls.append(("dates", store.root, symbol))
        return dates

    def contract_coverage(store, symbol):
        calls.append(("contracts", store.root, symbol))
        return contracts

    monkeypatch.setattr(runner.reports.catalog, "candle_coverage", candle_coverage)
    monkeypatch.setattr(runner.reports.catalog, "expiry_dates_coverage", expiry_coverage)
    monkeypatch.setattr(runner.reports.catalog, "contract_coverage", contract_coverage)
    runner.show_catalog(["NIFTY", "VEDL"])
    symbols = ["NSE:NIFTY50-INDEX", "NSE:VEDL-EQ"]
    assert json.loads(runner.PATHS.catalog_file.read_text(encoding="utf-8")) == {
        symbol: {"candles": candles, "expiry_dates": dates, "contracts": contracts} for symbol in symbols
    }
    assert calls == [
        (kind, runner.PATHS.history_cache_dir if kind == "candles" else runner.PATHS.option_data_dir, symbol)
        for symbol in symbols for kind in ("candles", "dates", "contracts")
    ]


def test_local_greeks_report_preserves_actions_csv_and_monthly_totals(local_report_runner, monkeypatch, caplog):
    import logging
    import pandas as pd

    runner = local_report_runner
    symbol = "NSE:NIFTY50-INDEX"
    cases = [
        ("2025-12", "expired", 0, 1, "skip: outside period"),
        ("2026-01", "expired", 1, 0, "download"),
        ("2026-01", "expired", 2, 0, "download"),
        ("2026-02", "expired", 0, 0, "skip: complete"),
        ("2026-02", "history", 1, 0, "active History: historical Greeks unavailable"),
        ("2026-02", "history", 0, 1, "download active History: historical Greeks unavailable"),
        ("2026-03", "history", 0, 1, "skip: outside period"),
    ]
    rows = [
        {"symbol": symbol, "month": month, "history_source": source, "options": missing + pending + 1,
         "with_greeks": 1, "without_greeks": missing, "no_data": 0, "not_downloaded": pending}
        for month, source, missing, pending, _ in cases
    ]

    def coverage(store, actual_symbol):
        assert store.root == runner.PATHS.option_data_dir
        assert actual_symbol == symbol
        return rows

    monkeypatch.setattr(runner.reports.catalog, "greeks_coverage", coverage)
    with caplog.at_level(logging.INFO):
        runner.show_greeks_report(["NIFTY"], "2026-01", "2026-02")
    saved = pd.read_csv(runner.PATHS.greeks_report_file)
    assert saved.to_dict("records") == [{**row, "action": case[4]} for row, case in zip(rows, cases)]
    assert "2026-01  with     2  without     3  not downloaded     0  no data     0  -> download" in caplog.text


def test_local_reports_preserve_empty_results_and_surface_read_errors(local_report_runner, monkeypatch, caplog):
    import json

    runner = local_report_runner
    monkeypatch.setattr(runner, "_watchlist", lambda symbols: [])
    runner.show_catalog([])
    assert json.loads(runner.PATHS.catalog_file.read_text(encoding="utf-8")) == {}
    runner.show_greeks_report([])
    assert not runner.PATHS.greeks_report_file.exists()
    assert "No contract lists saved under" in caplog.text
    monkeypatch.setattr(runner, "_watchlist", lambda symbols: ["NIFTY"])

    def corrupt_data(*args):
        raise OSError("Corrupt saved data")

    monkeypatch.setattr(runner.reports.catalog, "greeks_coverage", corrupt_data)
    with pytest.raises(OSError, match="Corrupt saved data"):
        runner.show_greeks_report(["NIFTY"])
    monkeypatch.setattr(runner.reports.catalog, "candle_coverage", corrupt_data)
    with pytest.raises(OSError, match="Corrupt saved data"):
        runner.show_catalog(["NIFTY"])


@pytest.fixture
def local_timer_runner(monkeypatch):
    from types import SimpleNamespace
    from local_runner import run_local

    calls = []

    def trigger(name):
        def user_function(timer):
            assert timer is None
            calls.append((name, os.environ["TEST_MODE"]))
        return SimpleNamespace(_function=SimpleNamespace(get_user_function=lambda: user_function))

    app = SimpleNamespace(**{name: trigger(name) for name in ("daily_job", "option_chain_fetcher", "daily_market_backup")})
    monkeypatch.setitem(sys.modules, "function_app", app)
    monkeypatch.setattr(run_local, "_init_local_env", lambda: calls.append(("environment",)))
    monkeypatch.setenv("TEST_MODE", "unset")
    return run_local, app, calls


@pytest.mark.parametrize(("job", "expected"), [
    ("daily", ["daily_job"]), ("chain", ["option_chain_fetcher"]),
    ("all", ["daily_job", "option_chain_fetcher"]), ("backup", ["daily_market_backup"]),
])
@pytest.mark.parametrize("prod", [False, True])
def test_local_timer_cli_preserves_dispatch_order_and_environment(local_timer_runner, monkeypatch, job, expected, prod):
    runner, _, calls = local_timer_runner
    monkeypatch.setattr(sys, "argv", ["run_local.py", job, *(["--prod"] if prod else [])])
    assert runner.main() == 0
    assert calls == [("environment",), *[(name, "false" if prod else "true") for name in expected]]


def test_local_timer_cli_skips_unregistered_jobs_with_warning(local_timer_runner, monkeypatch, caplog):
    runner, app, calls = local_timer_runner
    del app.daily_job
    monkeypatch.setattr(sys, "argv", ["run_local.py", "all"])
    assert runner.main() == 0
    assert calls == [("environment",), ("option_chain_fetcher", "true")]
    assert "daily_job is not registered with the current settings; skipping" in caplog.text


def test_local_timer_cli_surfaces_job_errors_without_running_later_jobs(local_timer_runner, monkeypatch):
    runner, app, calls = local_timer_runner

    def fail(timer):
        raise RuntimeError("Timer failed")

    app.daily_job._function.get_user_function = lambda: fail
    monkeypatch.setattr(sys, "argv", ["run_local.py", "all"])
    with pytest.raises(RuntimeError, match="Timer failed"):
        runner.main()
    assert calls == [("environment",)]


def test_local_runner_locks_release_after_process_termination(tmp_path):
    store, underlying = tmp_path / "store", tmp_path / "underlying"
    script = """
import sys, time
from local_runner import run_local
class Source:
    def __init__(self, path):
        pass
    def sync(self, symbols, years):
        print("ready", flush=True)
        while True:
            time.sleep(1)
run_local.LocalCandleHistory = Source
run_local.request_logger.count_requests = lambda path: 0
run_local.download_history(["NIFTY"], cache_dir=sys.argv[1])
"""
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script, str(underlying)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "ready"
        with pytest.raises(RuntimeError, match="Another download worker"):
            DownloadQueue(store, underlying, lambda *args: None, start_worker=False)
    finally:
        process.terminate()
        process.communicate(timeout=10)
    queue = DownloadQueue(store, underlying, lambda *args: None, start_worker=False)
    queue.close()


def test_importing_local_runner_does_not_change_working_directory(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root)}
    result = subprocess.run(
        [sys.executable, "-c", "import os; before = os.getcwd(); import local_runner.run_local; assert os.getcwd() == before"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_unexpected_worker_exit_is_reported_instead_of_leaving_a_stuck_job(tmp_path):
    def fail(*args):
        raise SystemExit("unexpected worker exit")

    queue = DownloadQueue(tmp_path, tmp_path / "underlying", fail)
    try:
        queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        wait_for(lambda: queue._fatal)
        with pytest.raises(RuntimeError, match="worker stopped unexpectedly"):
            queue.jobs()
    finally:
        queue.close()


def test_unfinished_jobs_cannot_resume_with_a_different_underlying_directory(tmp_path):
    root = tmp_path / "store"
    first = DownloadQueue(root, tmp_path / "first", lambda *args: None, start_worker=False)
    first.enqueue("NIFTY", "2020-01-01", "2020-01-02")
    first.close()

    with pytest.raises(RuntimeError, match="different underlying"):
        DownloadQueue(root, tmp_path / "second", lambda *args: None, start_worker=False)


@pytest.mark.parametrize("active", [False, True])
def test_local_download_uses_configured_paths_and_selected_dates(tmp_path, monkeypatch, active):
    from datetime import date, timedelta
    from local_runner import option_download, run_local

    requests, underlying_calls, active_calls = [], [], []
    start = (date.today() - timedelta(days=3)).isoformat() if active else "2020-01-01"
    end = (date.today() - timedelta(days=2)).isoformat() if active else "2020-01-02"
    expiry = (date.today() + timedelta(days=20)).isoformat() if active else "2020-01-03"

    class Client:
        def expiry_dates(self, data):
            requests.append(("expiry", data))
            return {"s": "ok", "data": {"expiry_dates": {"futures": [], "options": [] if active else [expiry]}}}

        def history_underlying_symbols(self, data):
            requests.append(("contracts", data))
            return {"s": "ok", "data": {"contracts": {"futures": [], "options": ["NSE:TESTCE"]}}}

        def fno_historical_data(self, data):
            requests.append(("candles", data))
            return {"s": "no_data"}

        def history(self, data):
            requests.append(("active candles", data))
            return {"s": "no_data"}

    class Source:
        def __init__(self, path, check):
            self.path = path

        def sync_range(self, symbols, start, end):
            underlying_calls.append((self.path, symbols, start, end))
            return []

    class Auth:
        def get_fyers_client(self):
            return Client()

    monkeypatch.setattr(run_local, "_init_local_env", lambda **kwargs: None)
    monkeypatch.setattr(run_local, "BrokerAuth", Auth)
    monkeypatch.setattr(run_local, "LocalCandleHistory", Source)
    def active_contracts(symbol, first, last):
        active_calls.append((symbol, first, last))
        return {expiry: {"futures": [], "options": ["NSE:TESTCE"]}}

    monkeypatch.setattr(run_local, "load_active_contracts", active_contracts)
    defaults = option_download.load_download_settings()
    monkeypatch.setattr(option_download, "load_download_settings",
                        lambda: {**defaults, "enable_non_expired_expiries": active})
    store, underlying = tmp_path / "options", tmp_path / "candles"
    progress = []
    def report(phase, calls, detail=None, call_date=None):
        progress.append((phase, calls, detail))
        if detail and "contract_event_start" in detail:
            return len(progress)

    option_download.run_download(
        {"symbol": "NIFTY", "start": start, "end": end, "calls": 4},
        store, underlying, lambda: None, report,
    )

    assert underlying_calls == [(underlying, ("NIFTY",), start, end)]
    assert [kind for kind, _ in requests] == (["expiry", "active candles"] if active else ["expiry", "contracts", "candles"])
    assert requests[0][1]["symbol"] == "NSE:NIFTY50-INDEX"
    assert (store / "expiry-dates" / "NSE_NIFTY50-INDEX.json").exists()
    assert progress[-1] == ("contract candles", 6 if active else 7,
                            {"expiry": expiry, "processed": 1, "total": 1, "failed": 0})
    if active:
        assert active_calls == [("NSE:NIFTY50-INDEX", date.today().isoformat(),
                                 (date.fromisoformat(end) + timedelta(days=99)).isoformat())]
        assert requests[-1][1]["range_from"] == start
        assert requests[-1][1]["range_to"] == end
    else:
        assert active_calls == []


def test_underlying_range_reports_a_failed_window(tmp_path, monkeypatch):
    from local_runner.candle_history import DailyScheduler, FyersDataManager, LocalCandleHistory

    calls = []

    def sync_window(self, symbol, ranges, cache):
        calls.append(ranges[0][0].date().isoformat())
        return len(calls) == 1

    monkeypatch.setattr(FyersDataManager, "MAX_HISTORY_DAYS", 2)
    monkeypatch.setattr(DailyScheduler, "_sync_history_for_symbol", sync_window)

    assert LocalCandleHistory(tmp_path).sync_range(["NIFTY"], "2020-01-01", "2020-01-03") == ["NIFTY"]
    assert calls == ["2020-01-01", "2020-01-03"]


def test_underlying_range_reports_a_candle_save_failure(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from local_runner.candle_history import DailyScheduler, LocalCandleHistory, ParquetCacheManager
    from brokers import broker_data_manager as bdm

    monkeypatch.setattr(ParquetCacheManager, "clean_and_save_candles", lambda *args, **kwargs: False)
    monkeypatch.setattr(bdm.HistoryNormalizer, "to_candles", lambda *args: [{"timestamp": 1}])
    manager = SimpleNamespace(get_historical_data=lambda *args: {})
    instrument = SimpleNamespace(symbol="NIFTY")

    def sync_window(self, symbol, ranges, cache):
        try:
            return self._fetch_history_days(manager, "fake", instrument, cache, date(2020, 1, 1), date(2020, 1, 2))
        except OSError:
            return False

    monkeypatch.setattr(DailyScheduler, "_sync_history_for_symbol", sync_window)
    assert LocalCandleHistory(tmp_path).sync_range(["NIFTY"], "2020-01-01", "2020-01-02") == ["NIFTY"]


def test_date_range_limit_accepts_3660_days_but_rejects_longer():
    first = date(2010, 1, 1)
    assert validate_request("NIFTY", first.isoformat(), (first + timedelta(days=3659)).isoformat())
    with pytest.raises(ValueError, match="limited to 3660 days"):
        validate_request("NIFTY", first.isoformat(), (first + timedelta(days=3660)).isoformat())


@pytest.mark.parametrize("symbol,start,end", [
    ("../NIFTY", "2020-01-01", "2020-01-02"),
    ("NIFTY", "20200101", "2020-01-02"),
    ("NIFTY", "2020-01-02", "2020-01-01"),
    ("NIFTY", "2020-01-01", "9999-12-31"),
])
def test_invalid_jobs_are_not_queued(tmp_path, symbol, start, end):
    queue = DownloadQueue(tmp_path, tmp_path / "underlying", lambda *args: None, start_worker=False)
    try:
        with pytest.raises(ValueError):
            queue.enqueue(symbol, start, end)
        assert queue.jobs() == []
    finally:
        queue.close()
