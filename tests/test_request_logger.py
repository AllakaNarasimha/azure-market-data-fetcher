import requests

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
