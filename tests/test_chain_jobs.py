"""Direct unit tests for the background scans behind the chain viewer (chain_jobs.py)."""
import threading
import time

import pytest

from history_option_data.storage.chain_jobs import AvailabilityChecks, SelectorScans


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("Timed out waiting for the background scan")


class _Gate:
    """Lets a test hold a background call open until it chooses to release it."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def run(self, *args, _result=None, _error=None, **kwargs):
        self.calls.append((args, kwargs))
        self.entered.set()
        self.release.wait(timeout=5)
        if _error is not None:
            raise _error
        return _result


def test_availability_checks_reports_pending_then_the_completed_result(tmp_path, monkeypatch):
    gate = _Gate()
    monkeypatch.setattr("history_option_data.storage.chain_jobs.catalog.trading_day_availability",
                        lambda *a, **k: gate.run(*a, **k, _result=[{"day": "2026-01-01"}]))
    checks = AvailabilityChecks(store=object())
    try:
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "0", 2) == {"state": "pending"}
        gate.entered.wait(timeout=5)
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "0", 2) == {"state": "pending"}
        gate.release.set()
        wait_for(lambda: checks._future.done())
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "0", 2) == {
            "state": "complete", "days": [{"day": "2026-01-01"}]}
    finally:
        checks.close()


def test_availability_checks_ignores_a_different_request_until_the_running_one_finishes(tmp_path, monkeypatch):
    gate = _Gate()
    monkeypatch.setattr("history_option_data.storage.chain_jobs.catalog.trading_day_availability",
                        lambda *a, **k: gate.run(*a, **k, _result=[]))
    checks = AvailabilityChecks(store=object())
    try:
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "0", 2) == {"state": "pending"}
        gate.entered.wait(timeout=5)
        # A different request arrives while the first is still running: it must not start a second scan.
        assert checks.poll(tmp_path, "BANKNIFTY", "2026-02-01", "2026-02-02", "0", 2) == {"state": "pending"}
        assert len(gate.calls) == 1
        gate.release.set()
        wait_for(lambda: checks._future.done())
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "0", 2) == {"state": "complete", "days": []}
    finally:
        checks.close()


def test_availability_checks_logs_and_recovers_from_a_failed_abandoned_check(tmp_path, monkeypatch, caplog):
    gate = _Gate()
    monkeypatch.setattr("history_option_data.storage.chain_jobs.catalog.trading_day_availability",
                        lambda *a, **k: gate.run(*a, **k, _error=RuntimeError("scan failed")))
    checks = AvailabilityChecks(store=object())
    try:
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "0", 2) == {"state": "pending"}
        gate.entered.wait(timeout=5)
        gate.release.set()
        wait_for(lambda: checks._future is None or checks._future.done())
        with caplog.at_level("ERROR"):
            # A different key supersedes the failed future: its error is logged, not raised, and a new scan starts.
            result = checks.poll(tmp_path, "NIFTY", "2026-01-03", "2026-01-04", "0", 2)
        assert result == {"state": "pending"}
        assert any("abandoned availability check failed" in message for message in caplog.messages)
    finally:
        checks.close()


def test_availability_checks_reuses_the_live_discovery_snapshot_for_a_saved_only_check(tmp_path, monkeypatch):
    discovery_calls = []
    gate = _Gate()
    monkeypatch.setattr("history_option_data.storage.chain_jobs.catalog.trading_day_availability",
                        lambda *a, **k: gate.run(*a, **k, _result=[]))
    checks = AvailabilityChecks(store=object(),
                                expiry_discovery=lambda symbol, start, end: discovery_calls.append(1) or {"ok": True})
    try:
        # Live check (local="0"): runs expiry discovery once and remembers the snapshot for this exact range.
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "0", 2) == {"state": "pending"}
        gate.entered.wait(timeout=5)
        gate.release.set()
        wait_for(lambda: checks._future.done())
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "0", 2) == {"state": "complete", "days": []}
        assert discovery_calls == [1]

        gate.release.clear()
        # Saved-only (local="1"), same range: reuses the snapshot above, so discovery is not called again.
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "1", 2) == {"state": "pending"}
        gate.entered.wait(timeout=5)
        gate.release.set()
        wait_for(lambda: checks._future.done())
        assert checks.poll(tmp_path, "NIFTY", "2026-01-01", "2026-01-02", "1", 2) == {"state": "complete", "days": []}
        assert discovery_calls == [1]

        # Saved-only for a range with no prior live discovery: no snapshot to reuse.
        assert checks._discovery("NIFTY", "2026-03-01", "2026-03-02", True) is None
    finally:
        checks.close()


def test_selector_scans_reports_pending_then_results_and_caches_until_marked_stale(monkeypatch):
    results = {"calls": 0}

    def fake_scan(store, symbol):
        results["calls"] += 1
        return {"2026-01-01": [f"call-{results['calls']}"]}

    monkeypatch.setattr("history_option_data.storage.chain_jobs.catalog.option_day_expiries", fake_scan)
    scans = SelectorScans(store=object())
    try:
        assert scans.poll("NIFTY") == {"state": "pending"}
        wait_for(lambda: scans.poll("NIFTY")["state"] == "complete")
        first = scans.poll("NIFTY")
        assert first == {"state": "complete", "days": {"2026-01-01": ["call-1"]}}
        # Polling again without marking stale must not trigger a second scan.
        assert scans.poll("NIFTY") == first
        assert results["calls"] == 1

        scans.mark_stale()
        # A stale symbol keeps showing its last known result while a fresh scan runs in the background.
        assert scans.poll("NIFTY") == first
        wait_for(lambda: results["calls"] == 2)
        wait_for(lambda: scans.poll("NIFTY") == {"state": "complete", "days": {"2026-01-01": ["call-2"]}})
    finally:
        scans.close()


def test_selector_scans_discard_all_forgets_running_and_completed_scans(monkeypatch):
    gate = _Gate()
    monkeypatch.setattr("history_option_data.storage.chain_jobs.catalog.option_day_expiries",
                        lambda store, symbol: gate.run(store, symbol, _result={}))
    scans = SelectorScans(store=object())
    try:
        assert scans.poll("NIFTY") == {"state": "pending"}
        gate.entered.wait(timeout=5)
        scans.discard_all()
        gate.release.set()
        assert scans.poll("NIFTY") == {"state": "pending"}
    finally:
        scans.close()


def test_selector_scans_raises_and_clears_state_when_a_scan_fails(monkeypatch):
    monkeypatch.setattr("history_option_data.storage.chain_jobs.catalog.option_day_expiries",
                        lambda store, symbol: (_ for _ in ()).throw(RuntimeError("boom")))
    scans = SelectorScans(store=object())
    try:
        assert scans.poll("NIFTY") == {"state": "pending"}

        def failed():
            try:
                scans.poll("NIFTY")
            except RuntimeError as error:
                assert "Failed to scan saved option data" in str(error)
                return True
            return False

        wait_for(failed)
        # The failed result is cleared, so the next poll starts a fresh scan instead of raising again.
        assert scans.poll("NIFTY") == {"state": "pending"}
    finally:
        scans.close()
