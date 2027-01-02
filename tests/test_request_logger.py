import json
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from brokers.fyers_rate_limit import SharedCallRateLimiter, request_diagnostics
from local_runner import request_logger


def test_request_logger_records_requests_without_secrets_and_keeps_failures(tmp_path, monkeypatch):
    log = tmp_path / "http.log"
    calls = []

    def fake_request(self, method, url, **kwargs):
        calls.append(url)
        if "boom" in url:
            raise requests.ConnectionError("down")
        return type("Resp", (), {"status_code": 200, "json": lambda self: {"s": "error", "code": -360, "message": "limit"}})()

    monkeypatch.setattr(request_logger, "_original_request", fake_request)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)  # restored after the test
    request_logger.install(log)

    session = requests.Session()
    session.request("GET", "https://api.test/data/history?token=SECRET", params={"symbol": "SBIN", "token": "SECRET"})
    session.request("POST", "https://api.test/charts", json={"securityId": 1, "access_token": "SECRET"})
    try:
        session.request("GET", "https://api.test/boom")
    except requests.ConnectionError:
        pass

    text = log.read_text(encoding="utf-8")
    assert "SECRET" not in text
    assert "symbol=SBIN" in text and "securityId=1" in text and "status=ConnectionError" in text
    assert "result[s=error code=-360 message=limit]" in text
    assert request_logger.count_requests(log) == {
        "GET api.test/data/history": 1, "POST api.test/charts": 1, "GET api.test/boom": 1,
    }
    assert len(calls) == 3


@pytest.mark.parametrize(("error", "stage"), [
    (requests.ReadTimeout, "read"),
    (requests.ConnectTimeout, "connect"),
    (requests.exceptions.SSLError, "tls"),
    (requests.exceptions.ProxyError, "proxy"),
])
def test_request_diagnostics_record_failure_stage_without_exception_secrets(tmp_path, monkeypatch, error, stage):
    path = tmp_path / "http.log"

    def fail(*args, **kwargs):
        raise error("SECRET url=https://api.test?token=SECRET")

    monkeypatch.setattr(request_logger, "_original_request", fail)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    with pytest.raises(error):
        requests.Session().get("https://user:SECRET@api.test/history?token=SECRET&symbol=NIFTY",
                               headers={"Authorization": "Bearer SECRET"}, timeout=(10, 120))
    lines = path.read_text().splitlines()
    assert len(lines) == 2
    assert "status=started" in lines[0]
    assert f"stage={stage}" in lines[1]
    assert f"exceptions={error.__name__}" in lines[1]
    assert "timeout=(10, 120)" in lines[1]
    assert "response=not-completed" in lines[1]
    assert "SECRET" not in path.read_text()
    assert "user:" not in path.read_text()
    ids = [next(part.strip() for part in line.split("|") if "request_id=" in part) for line in lines]
    assert ids[0] == ids[1]
    assert request_logger.count_requests(path) == {"GET api.test/history": 1}


@pytest.mark.parametrize("status,json_body", [(429, True), (502, False)])
def test_request_diagnostics_preserve_http_status_and_safe_broker_result(tmp_path, monkeypatch, status, json_body):
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = status
    response.headers["Retry-After"] = "30"
    response.headers["Authorization"] = "SECRET"
    response._content = (json.dumps({"s": "error", "code": -360, "message": "limit SECRET\ninjected|field"}).encode()
                         if json_body else b"<html>SECRET upstream error</html>")
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    assert requests.Session().get("https://api.test/history?token=SECRET", timeout=(10, 120)) is response
    text = path.read_text()
    assert f"status={status}" in text
    assert "retry_after=30" in text
    assert "stage=response" in text
    assert "SECRET" not in text
    assert ("body=non-json" if not json_body else "code=-360") in text
    assert len(text.splitlines()) == 2


def test_request_diagnostics_separate_shared_admission_wait_from_http_time(tmp_path, monkeypatch):
    (tmp_path / "download-config.json").write_text(json.dumps({
        "max_calls_per_second": 1, "max_calls_per_minute": 200,
    }))
    now = [0.0]
    limiter = SharedCallRateLimiter(tmp_path, clock=lambda: now[0],
                                   sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
    limiter.acquire()
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = 200
    response._content = b'{"s":"ok"}'
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    monkeypatch.setattr(request_logger.time, "monotonic", lambda: now[0])
    request_logger.install(path)
    with limiter.slot():
        requests.Session().get("https://api.test/history")
    text = path.read_text()
    assert "admission_ms=1000" in text
    assert "ms=0" in text
    assert request_diagnostics() == {}


def test_request_diagnostics_are_isolated_between_parallel_requests(tmp_path, monkeypatch):
    (tmp_path / "download-config.json").write_text(json.dumps({
        "max_calls_per_second": 10, "max_calls_per_minute": 200,
    }))
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = 200
    response._content = b'{"s":"ok"}'
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)

    def call(index):
        with SharedCallRateLimiter(tmp_path).slot():
            requests.Session().get(f"https://api.test/history?symbol=CONTRACT{index}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(call, range(2)))
    lines = path.read_text().splitlines()
    identifiers = {}
    for line in lines:
        parts = [part.strip() for part in line.split("|")]
        contract = next(part for part in parts if part.startswith("symbol="))
        identifiers.setdefault(contract, set()).add(next(part for part in parts if part.startswith("request_id=")))
    assert len(lines) == 4
    assert all(len(values) == 1 for values in identifiers.values())
    assert identifiers["symbol=CONTRACT0"] != identifiers["symbol=CONTRACT1"]
    assert request_diagnostics() == {}


@pytest.mark.parametrize("fails", [False, True])
def test_request_diagnostics_report_log_write_failure_without_changing_http_result(tmp_path, monkeypatch, caplog, fails):
    path = tmp_path / "http.log"
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    path.mkdir()
    response = requests.Response()
    response.status_code = 200
    response._content = b'{"s":"ok"}'
    def request(*args, **kwargs):
        if fails:
            raise requests.ReadTimeout("SECRET")
        return response

    monkeypatch.setattr(request_logger, "_original_request", request)
    if fails:
        with pytest.raises(requests.ReadTimeout, match="SECRET"):
            requests.Session().get("https://api.test/history")
    else:
        assert requests.Session().get("https://api.test/history") is response
    assert "Could not write HTTP request diagnostics" in caplog.text
    assert "SECRET" not in caplog.text


def test_request_diagnostics_redact_session_credentials_echoed_by_broker(tmp_path, monkeypatch):
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = 200
    response._content = b'{"s":"error","message":"Bearer SECRET rejected"}'
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    session = requests.Session()
    session.headers["Authorization"] = "Bearer SECRET"
    assert session.get("https://api.test/history") is response
    assert "SECRET" not in path.read_text()
    assert "message=[redacted] rejected" in path.read_text()


def test_request_diagnostics_do_not_consume_streamed_response(tmp_path, monkeypatch):
    class StreamingResponse(requests.Response):
        @property
        def content(self):
            raise AssertionError("Diagnostics must not read a streamed body")

    path = tmp_path / "http.log"
    response = StreamingResponse()
    response.status_code = 200
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    assert requests.Session().get("https://api.test/history", stream=True) is response
    assert "body=streamed" in path.read_text()


@pytest.mark.parametrize(("status", "content"), [
    (502, b"<html>\r\nBad gateway\r\n" + b"x" * 6404 + b"\r\n</html>"),
    (200, b'{ "s": "error", "code": -360, "message": "Too many requests" }\r\n'),
    (500, b"\x00\xff\x80binary response"),
])
def test_failed_response_is_saved_in_full_and_linked_without_changing_it(tmp_path, monkeypatch, status, content):
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = status
    response._content = content
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)

    assert requests.Session().get("https://api.test/history") is response
    files = list((tmp_path / "http_responses").glob("*.body"))
    assert len(files) == 1
    assert files[0].read_bytes() == content
    assert response.content == content
    text = path.read_text()
    assert f"response_file=http_responses/{files[0].name}" in text
    assert f"request_id={files[0].stem}" in text
    assert "response_redacted=False" in text
    assert request_logger.count_requests(path) == {"GET api.test/history": 1}


def test_failed_response_redacts_credentials_without_masking_dates_or_contracts(tmp_path, monkeypatch):
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = 502
    response._content = (b'{"s":"error", "details":{"access_token":"RESPONSE_SECRET"},'
                         b'"message":"REQUEST_SECRET and RESPONSE_SECRET failed"}')
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)

    assert requests.Session().get("https://api-t1.test/history", timeout=(10, 120),
                                 params={"date_format": "1", "symbol": "NIFTY12000PE",
                                         "range_from": "2026-09-21", "token": "REQUEST_SECRET"}) is response
    content = next((tmp_path / "http_responses").glob("*.body")).read_bytes()
    assert b"REQUEST_SECRET" not in content
    assert b"RESPONSE_SECRET" not in content
    assert b'"access_token":"[redacted]"' in content
    text = path.read_text()
    assert "REQUEST_SECRET" not in text
    assert "RESPONSE_SECRET" not in text
    assert "response_redacted=True" in text
    assert "api-t1.test/history" in text
    assert "timeout=(10, 120)" in text
    assert "symbol=NIFTY12000PE" in text
    assert "range_from=2026-09-21" in text
    assert b"REQUEST_SECRET" in response.content


def test_response_save_failure_is_reported_without_changing_http_result(tmp_path, monkeypatch, caplog):
    path = tmp_path / "http.log"
    (tmp_path / "http_responses").write_text("blocked", encoding="utf-8")
    response = requests.Response()
    response.status_code = 502
    response._content = b"Bad gateway"
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    assert requests.Session().get("https://api.test/history") is response
    assert "response_file=save-failed" in path.read_text()
    assert "Could not save HTTP response body" in caplog.text


@pytest.mark.parametrize("content", [b'{"s":"ok","candles":[[1,2,3]]}', b'{"s":"no_data"}'])
def test_successful_responses_are_not_archived(tmp_path, monkeypatch, content):
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = 200
    response._content = content
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    assert requests.Session().get("https://api.test/history") is response
    assert not (tmp_path / "http_responses").exists()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_response_only_credentials_are_redacted_in_original_encoding(tmp_path, monkeypatch, encoding):
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = 502
    text = '{"s":"error", "access_token":"SECRET", "message":"SECRET rejected"}'
    response._content = text.encode(encoding)
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    assert requests.Session().get("https://api.test/history") is response
    saved = next((tmp_path / "http_responses").glob("*.body")).read_bytes().decode(encoding)
    assert saved == text.replace("SECRET", "[redacted]")


def test_empty_authorization_value_does_not_corrupt_response_capture(tmp_path, monkeypatch):
    path = tmp_path / "http.log"
    response = requests.Response()
    response.status_code = 502
    response._content = b"Bad gateway"
    monkeypatch.setattr(request_logger, "_original_request", lambda *args, **kwargs: response)
    monkeypatch.setattr(requests.Session, "request", requests.Session.request)
    request_logger.install(path)
    assert requests.Session().get("https://api.test/history", headers={"Authorization": "Bearer "}) is response
    assert next((tmp_path / "http_responses").glob("*.body")).read_bytes() == response.content
