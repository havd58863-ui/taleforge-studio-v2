"""Provider retries must distinguish a transient failure from a permanent one.

Driven against a real local HTTP server so the requests/raise_for_status code
path is exercised end to end instead of being mocked.
"""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.services.llm_client import LLMClient, LLMError, is_retryable_error


class _Handler(BaseHTTPRequestHandler):
    statuses: list = []
    attempts: int = 0

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        type(self).attempts += 1
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        index = min(type(self).attempts - 1, len(type(self).statuses) - 1)
        status = type(self).statuses[index]
        body = b'{"choices":[{"message":{"content":"ok"}}],"message":{"content":"ok"}}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        return


@pytest.fixture()
def server():
    def _serve(statuses):
        handler = type("_H", (_Handler,), {"statuses": statuses, "attempts": 0})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{httpd.server_address[1]}", handler
        httpd.shutdown()
        httpd.server_close()

    return _serve


def _client(monkeypatch, base_url: str) -> LLMClient:
    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_BASE_URL", base_url)
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MAX_RETRIES", "2")
    monkeypatch.setenv("LLM_RETRY_BASE_SECONDS", "0.01")
    return LLMClient()


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_client_errors_are_not_retried(monkeypatch, server, status):
    for base_url, handler in server([status, 200]):
        client = _client(monkeypatch, base_url)

        with pytest.raises(LLMError):
            client.complete("system", "user")

        assert handler.attempts == 1


def test_server_errors_are_retried(monkeypatch, server):
    for base_url, handler in server([503, 503, 503]):
        client = _client(monkeypatch, base_url)

        with pytest.raises(LLMError):
            client.complete("system", "user")

        assert handler.attempts == 3


def test_recovery_after_a_transient_failure(monkeypatch, server):
    for base_url, handler in server([502, 200]):
        client = _client(monkeypatch, base_url)

        result = client.complete("system", "user")

        assert handler.attempts == 2
        assert result.text


def test_rate_limit_is_retried(monkeypatch, server):
    for base_url, handler in server([429, 200]):
        client = _client(monkeypatch, base_url)

        result = client.complete("system", "user")

        assert handler.attempts == 2
        assert result.text


class _Status(Exception):
    def __init__(self, status: int) -> None:
        super().__init__("boom")
        self.response = type("R", (), {"status_code": status})()


@pytest.mark.parametrize(
    "status,expected",
    [
        (400, False),
        (401, False),
        (403, False),
        (404, False),
        (409, True),
        (408, True),
        (429, True),
        (500, True),
        (503, True),
        (599, True),
    ],
)
def test_retryable_classification(status, expected):
    assert is_retryable_error(_Status(status)) is expected


def test_network_errors_are_retryable():
    import requests

    assert is_retryable_error(requests.Timeout("slow"))
    assert is_retryable_error(requests.ConnectionError("reset"))
    assert not is_retryable_error(ValueError("bad json"))
