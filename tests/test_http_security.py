"""Regression tests for external HTTP transport boundaries."""
from __future__ import annotations

from pathlib import Path

import pytest
import requests

from app.services.llm_client import LLMClient
from app.services.market_data_service import MarketDataService
from app.services.ollama_runtime_service import OllamaServer
from app.services.prefect_orchestration_service import PrefectOrchestrationService
from scripts.verify_upload import remote_files


class _Response:
    def __init__(self, payload=None, status_code=200):
        self._payload = payload or {}
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_llm_model_list_request_has_a_fixed_timeout(monkeypatch):
    monkeypatch.setenv("LLM_TIMEOUT", "120")
    seen = {}

    def fake_get(url, *, timeout):
        seen.update(url=url, timeout=timeout)
        return _Response({"models": [{"name": "gemma4:31b"}]})

    monkeypatch.setattr(requests, "get", fake_get)
    client = LLMClient()
    client.provider = "ollama"
    client.base_url = "http://127.0.0.1:11434"
    assert client.list_models() == ["gemma4:31b"]
    assert seen == {"url": "http://127.0.0.1:11434/api/tags", "timeout": 15}


def test_market_catalogue_http_uses_https_allowlist_and_timeout(monkeypatch):
    seen = {}

    def fake_get(url, *, headers, timeout):
        seen.update(url=url, headers=headers, timeout=timeout)
        return _Response({"works": []})

    monkeypatch.setattr(requests, "get", fake_get)
    result = MarketDataService._http_json(
        "https://openlibrary.org/subjects/bedtime.json?limit=10"
    )
    assert result == {"works": []}
    assert seen["timeout"] == 45
    assert seen["headers"]["User-Agent"].startswith("TaleForgeStudio/")


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://openlibrary.org/subjects/bedtime.json",
        "https://evil.example/metadata",
        "https://user:password@openlibrary.org/subjects/bedtime.json",
    ],
)
def test_market_catalogue_http_rejects_untrusted_urls_before_network(monkeypatch, url):
    monkeypatch.setattr(
        requests, "get",
        lambda *args, **kwargs: pytest.fail("untrusted URL must not reach the HTTP client"),
    )
    with pytest.raises(ValueError, match="trusted HTTPS"):
        MarketDataService._http_json(url, retries=1)


def test_ollama_server_lists_models_via_validated_http_client(monkeypatch):
    seen = {}

    def fake_get(url, *, timeout):
        seen.update(url=url, timeout=timeout)
        return _Response({"models": [{"name": "gemma4:31b"}]})

    monkeypatch.setattr(requests, "get", fake_get)
    server = OllamaServer(binary=Path("/tmp/ollama"), models_dir=Path("/tmp/models"))
    assert server.list_models() == ["gemma4:31b"]
    assert seen == {"url": "http://127.0.0.1:11434/api/tags", "timeout": 15}


def test_ollama_server_rejects_unsafe_host_before_network(monkeypatch):
    server = OllamaServer(
        binary=Path("/tmp/ollama"),
        models_dir=Path("/tmp/models"),
        host="file:///etc/passwd",
    )
    monkeypatch.setattr(
        requests, "get",
        lambda *args, **kwargs: pytest.fail("invalid Ollama base URL must not reach HTTP client"),
    )
    with pytest.raises(ValueError, match="HTTP or HTTPS"):
        server.list_models()


def test_prefect_health_probe_uses_http_client_with_timeout(monkeypatch):
    seen = {}

    def fake_get(url, *, headers, timeout):
        seen.update(url=url, headers=headers, timeout=timeout)
        return _Response(status_code=204)

    monkeypatch.setenv("PREFECT_API_URL", "https://prefect.example.test/api")
    monkeypatch.setattr(requests, "get", fake_get)
    assert PrefectOrchestrationService._prefect_api_reachable("https://prefect.example.test/api") is True
    assert seen["url"] == "https://prefect.example.test/api/health"
    assert seen["timeout"] == 1.5


def test_prefect_health_probe_rejects_non_http_url(monkeypatch):
    monkeypatch.setenv("PREFECT_API_URL", "file:///etc/passwd")
    monkeypatch.setattr(
        requests, "get",
        lambda *args, **kwargs: pytest.fail("invalid Prefect URL must not reach HTTP client"),
    )
    assert PrefectOrchestrationService._prefect_api_reachable("file:///etc/passwd") is False


def test_prefect_availability_reads_saved_profile_api_url(monkeypatch):
    from types import SimpleNamespace

    import prefect.settings

    monkeypatch.delenv("PREFECT_API_URL", raising=False)
    monkeypatch.setattr(
        prefect.settings,
        "PREFECT_API_URL",
        SimpleNamespace(value=lambda: "https://prefect.example.test/api"),
    )
    monkeypatch.setattr(
        requests,
        "get",
        lambda *args, **kwargs: (_ for _ in ()).throw(requests.ConnectionError("offline")),
    )
    assert PrefectOrchestrationService._prefect_available() is False


def test_remote_inventory_rejects_repo_path_injection(monkeypatch):
    monkeypatch.setattr(
        requests, "get",
        lambda *args, **kwargs: pytest.fail("invalid repository selector must not reach HTTP client"),
    )
    with pytest.raises(SystemExit) as exc:
        remote_files("../attacker/../../private")
    assert "owner/repository" in str(exc.value)
