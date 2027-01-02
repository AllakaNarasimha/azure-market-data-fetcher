"""A loopback calculation server owned by the viewer process."""

import logging
import multiprocessing
import signal
import sqlite3
import threading
from contextlib import closing
from pathlib import Path


def _queue_snapshot(store_dir: Path) -> list[tuple[int, str, int]]:
    path = Path(store_dir) / ".download_queue.sqlite3"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
        return connection.execute("SELECT id, state, calls FROM jobs ORDER BY id").fetchall()


def _run_calculation_server(control, store_dir, underlying_dir, journal_path) -> None:
    from history_option_data.storage.chain_server import ViewerHTTPServer, build_api, make_handler

    signal.signal(signal.SIGINT, signal.SIG_IGN)
    api = None
    general_api = None
    server = None
    try:
        api = build_api(store_dir, underlying_dir, journal_path)
        api._queue_snapshot_provider = lambda: _queue_snapshot(store_dir)
        general_api = build_api(store_dir, underlying_dir, journal_path)
        general_api._queue_snapshot_provider = lambda: _queue_snapshot(store_dir)
        server = ViewerHTTPServer(("127.0.0.1", 0), make_handler(api, general_api=general_api))
        control.send(("ready", server.server_port))

        def watch_parent():
            try:
                control.recv()
            except EOFError:
                pass
            try:
                api._research_runs.close()
            finally:
                server.shutdown()

        monitor = threading.Thread(target=watch_parent, name="calculation-parent", daemon=True)
        monitor.start()
        server.serve_forever()
    except Exception as error:
        logging.exception("Calculation service failed")
        try:
            control.send(("error", str(error)))
        except (BrokenPipeError, EOFError, OSError):
            pass
        raise
    finally:
        if server is not None:
            server.server_close()
        try:
            if api is not None:
                api.close()
        finally:
            try:
                if general_api is not None:
                    general_api.close()
            finally:
                control.close()


class CalculationService:
    def __init__(self, store_dir, underlying_dir, journal_path):
        context = multiprocessing.get_context("spawn")
        self._control, child = context.Pipe()
        self._process = context.Process(
            target=_run_calculation_server, args=(child, store_dir, underlying_dir, journal_path),
            name="option-calculations",
        )
        self._lock = threading.Lock()
        self._inflight = 0
        try:
            self._process.start()
            child.close()
            if not self._control.poll(30):
                raise RuntimeError("Calculation service did not start within 30 seconds")
            state, value = self._control.recv()
            if state != "ready":
                raise RuntimeError(f"Calculation service failed to start: {value}")
            self.url = f"http://127.0.0.1:{value}"
        except BaseException:
            child.close()
            self._control.close()
            if self._process.is_alive():
                self._process.terminate()
                self._process.join(timeout=5)
            raise

    @property
    def pid(self) -> int:
        pid = self._process.pid
        if pid is None:
            raise RuntimeError("Calculation service has not started")
        return pid

    def status(self) -> dict:
        if not self._process.is_alive():
            raise RuntimeError(f"Calculation service exited with code {self._process.exitcode}")
        with self._lock:
            return {"active_requests": self._inflight}

    def begin_request(self) -> None:
        with self._lock:
            self._inflight += 1

    def end_request(self) -> None:
        with self._lock:
            self._inflight -= 1

    def close(self) -> None:
        if self._process.is_alive():
            try:
                self._control.send("shutdown")
            except (BrokenPipeError, EOFError, OSError) as error:
                logging.warning("Could not request calculation service shutdown: %s", error)
            self._process.join(timeout=60)
        self._control.close()
        if self._process.is_alive():
            raise RuntimeError(f"Calculation service {self.pid} did not stop")
        if self._process.exitcode != 0:
            raise RuntimeError(f"Calculation service exited with code {self._process.exitcode}")
