"""Local-only log of every outgoing HTTP request made through `requests`.

Both broker SDKs (Fyers, Dhan) and the app's own downloads go through `requests`, so patching
`Session.request` here covers all of them without touching app code. Only `run_local.py` calls
`install()`, so nothing is logged when the function app runs in Azure.

Start and outcome lines share a request ID. Admission time is measured separately from HTTP time;
failures record the transport stage and exception types, not exception text. Failed response bodies
are saved separately with credentials redacted. Request headers and bodies are never written.
"""
import json
import logging
import time
import uuid
from collections import Counter
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import requests

from brokers.fyers_rate_limit import request_diagnostics

log = logging.getLogger(__name__)
LOGGED_FIELDS = (
    "symbol", "symbols", "resolution", "range_from", "range_to", "expiry_date", "strikecount",
    "securityId", "fromDate", "toDate", "interval",
    "include_oi", "include_greeks",
)
RESULT_KEYS = ("s", "code", "message")
SECRET_FIELDS = {
    "authorization", "proxyauthorization", "token", "accesstoken", "refreshtoken",
    "apikey", "apisecret", "appid", "clientid", "clientsecret", "password",
    "secret", "authcode", "cookie", "setcookie",
}
_original_request = requests.Session.request


def _safe_text(value, secrets: list[str]) -> str:
    text = str(value)
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return "".join(" " if char in "|\r\n" or ord(char) < 32 else char for char in text)[:160]


def _credentials(source) -> list[str]:
    secrets = []
    if isinstance(source, Mapping):
        for key, value in source.items():
            name = str(key).lower().replace("_", "").replace("-", "")
            if name in SECRET_FIELDS and isinstance(value, str) and value:
                secrets.append(value)
                if name in {"authorization", "proxyauthorization"}:
                    token = value.rsplit(" ", 1)[-1]
                    if token:
                        secrets.append(token)
                        if ":" in token:
                            secrets.extend(part for part in token.split(":", 1) if part)
            elif isinstance(value, (Mapping, list)):
                secrets.extend(_credentials(value))
    elif isinstance(source, list):
        for value in source:
            secrets.extend(_credentials(value))
    return secrets


def _secret_values(url: str, kwargs: dict, session_headers) -> list[str]:
    sources = [dict(parse_qsl(urlsplit(url).query)), kwargs.get("params"), kwargs.get("json"), kwargs.get("data"),
               session_headers, kwargs.get("headers")]
    parts = urlsplit(url)
    secrets = [value for value in (parts.username, parts.password) if value]
    for source in sources:
        secrets.extend(_credentials(source))
    auth = kwargs.get("auth")
    if isinstance(auth, tuple):
        secrets.extend(value for value in auth if isinstance(value, str) and value)
    return sorted(secrets, key=len, reverse=True)


def _api_result(body, secrets: list[str]) -> str:
    """The broker's own verdict from the JSON body (s/code/message): HTTP 200 can still carry an error such as a rate limit."""
    if not isinstance(body, dict):
        return ""
    return "result[" + " ".join(f"{key}={_safe_text(body[key], secrets)}" for key in RESULT_KEYS if key in body) + "]"


def _save_response(log_path: Path, request_id: str, content: bytes, secrets: list[str]) -> str:
    original = content
    for secret in sorted({value for value in secrets if value}, key=len, reverse=True):
        for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
            content = content.replace(secret.encode(encoding, errors="surrogatepass"), "[redacted]".encode(encoding))
        content = content.replace(json.dumps(secret)[1:-1].encode("utf-8"), b"[redacted]")
    relative = Path("http_responses") / f"{request_id}.body"
    target = log_path.parent / relative
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(content)
    except OSError as error:
        log.error("Could not save HTTP response body to %s (%s)", target, type(error).__name__)
        return "response_file=save-failed"
    return f"response_file={relative.as_posix()} response_redacted={content != original}"


def _fields(url: str, kwargs: dict, secrets: list[str]) -> str:
    sources = [dict(parse_qsl(urlsplit(url).query)), kwargs.get("params"), kwargs.get("json"), kwargs.get("data")]
    parts = []
    for source in sources:
        if isinstance(source, dict):
            parts += [f"{key}={_safe_text(source[key], secrets)}" for key in LOGGED_FIELDS if key in source]
    return " ".join(parts)


def _failure_details(error: Exception) -> str:
    stage = ("connect" if isinstance(error, requests.ConnectTimeout) else
             "read" if isinstance(error, requests.ReadTimeout) else
             "proxy" if isinstance(error, requests.exceptions.ProxyError) else
             "tls" if isinstance(error, requests.exceptions.SSLError) else
             "connection" if isinstance(error, requests.ConnectionError) else "request")
    chain, seen = [], set()
    current: BaseException | None = error
    while isinstance(current, BaseException) and id(current) not in seen and len(chain) < 6:
        seen.add(id(current))
        chain.append(type(current).__name__)
        current = current.__cause__ or current.__context__ or getattr(current, "reason", None)
    return f"stage={stage} exceptions={'->'.join(chain)} response=not-completed"


def install(log_path) -> None:
    """Append start and outcome diagnostics to `log_path`; safe to call more than once."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    def write(method: str, url: str, status, started: float, kwargs: dict, diagnostics: dict,
              secrets: list[str], result: str = "") -> None:
        try:
            parts = urlsplit(str(url))
            line = " | ".join([
                datetime.now().astimezone().isoformat(timespec="milliseconds"), method.upper(),
                _safe_text(f"{parts.hostname}{':' + str(parts.port) if parts.port else ''}{parts.path}", secrets),
                f"status={status}", f"ms={int((time.monotonic() - started) * 1000)}",
                f"request_id={diagnostics['request_id']}",
                f"admission_ms={diagnostics.get('admission_ms', 'not-tracked')}",
                f"timeout={_safe_text(kwargs.get('timeout', 'default'), secrets)}",
                _fields(str(url), kwargs, secrets), result,
            ]).rstrip(" |")
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except (OSError, ValueError) as error:
            log.error("Could not write HTTP request diagnostics to %s (%s)", path, type(error).__name__)

    def logged_request(self, method, url, **kwargs):
        started = time.monotonic()
        diagnostics = {**request_diagnostics()}
        diagnostics["request_id"] = uuid.uuid4().hex
        secrets = _secret_values(str(url), kwargs, self.headers)
        write(method, url, "started", started, kwargs, diagnostics, secrets, "stage=dispatch")
        try:
            response = _original_request(self, method, url, **kwargs)
        except Exception as ex:
            write(method, url, type(ex).__name__, started, kwargs, diagnostics, secrets, _failure_details(ex))
            raise
        headers = getattr(response, "headers", {})
        retry_after = headers.get("Retry-After", "")
        retry_after = retry_after if str(retry_after).isdecimal() else "not-recorded"
        content = None if kwargs.get("stream") else getattr(response, "content", None)
        size = len(content) if isinstance(content, bytes) else "unknown"
        elapsed = getattr(response, "elapsed", None)
        headers_ms = int(elapsed.total_seconds() * 1000) if elapsed is not None else "unknown"
        body = None
        api_result = "body=streamed"
        failed = response.status_code >= 400
        if not kwargs.get("stream"):
            try:
                body = response.json()
            except ValueError:
                api_result = "body=non-json"
            else:
                failed = failed or isinstance(body, dict) and body.get("s") == "error"
                if failed:
                    secrets.extend(_credentials(body))
                api_result = _api_result(body, secrets)
        saved = ""
        if failed:
            saved = (_save_response(path, diagnostics["request_id"], content, secrets)
                     if isinstance(content, bytes) else "response_file=not-captured")
        result = (f"stage=response bytes={size} retry_after={retry_after} "
                  f"headers_ms={headers_ms} {api_result} {saved}").rstrip()
        write(method, url, response.status_code, started, kwargs, diagnostics, secrets, result)
        return response

    requests.Session.request = logged_request


def count_requests(log_path) -> Counter:
    """Count logged requests per 'METHOD host/path'; empty when the log does not exist yet."""
    counts: Counter = Counter()
    path = Path(log_path)
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = [part.strip() for part in line.split("|")]
            if len(parts) >= 3 and "status=started" not in parts:
                counts[f"{parts[1]} {parts[2]}"] += 1
    return counts
