"""Security regressions for XML ingestion and external HTTP/model references."""
from __future__ import annotations

import ast
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from PIL import Image

from app.services.quality_service import QualityService
from defusedxml import ElementTree as SafeET

from app.services.ebook_service import _parse_xml
from app.services.llm_client import LLMClient
from app.services.market_data_service import MarketDataService
from app.services.ollama_runtime_service import OllamaServer
from app.services.prefect_orchestration_service import PrefectOrchestrationService
from app.services.story_ingest_service import StoryIngestError, StoryIngestService
from hf_revision import resolve_hf_revision
from app.services.image_engine_service import _lora_load_kwargs
from scripts.verify_upload import remote_files

ROOT = Path(__file__).resolve().parents[1]



def test_quality_image_requires_a_trusted_root_before_file_access(tmp_path):
    image_path = tmp_path / "input.png"
    Image.new("RGB", (512, 512), "white").save(image_path)

    with pytest.raises(ValueError, match="trusted root"):
        QualityService.evaluate_image(str(image_path))


def test_quality_image_rejects_absolute_image_paths_even_with_a_root(tmp_path):
    image_path = tmp_path / "input.png"
    Image.new("RGB", (512, 512), "white").save(image_path)
    with pytest.raises(ValueError, match="safe filename"):
        QualityService.evaluate_image(
            str(image_path),
            allowed_root=str(tmp_path),
        )


def test_quality_image_rejects_traversal_filename(tmp_path):
    with pytest.raises(ValueError, match="safe filename"):
        QualityService.evaluate_image(
            "../outside.png",
            allowed_root=str(tmp_path),
        )


def test_quality_image_rejects_symlink_escape_from_allowed_root(tmp_path):
    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    outside_image = tmp_path / "outside.png"
    Image.new("RGB", (512, 512), "white").save(outside_image)
    escape = allowed_root / "escape.png"
    try:
        escape.symlink_to(outside_image)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks are unavailable on this runner")

    with pytest.raises(ValueError, match="outside the trusted root"):
        QualityService.evaluate_image(
            escape.name,
            allowed_root=str(allowed_root),
        )


class _Response:
    def __init__(self, payload=None, status_code=200):
        self._payload = payload or {}
        self.status_code = status_code

    @property
    def is_redirect(self):
        return 300 <= self.status_code < 400

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_epub_xml_parser_rejects_dtd_and_entities():
    payload = (
        b'<!DOCTYPE root [<!ENTITY secret "not-for-expansion">]>'
        b'<root>&secret;</root>'
    )
    with pytest.raises(SafeET.ParseError, match="unsafe XML"):
        _parse_xml(payload)


def test_docx_ingestion_rejects_dtd_and_entities():
    xml = (
        b'<!DOCTYPE w:document [<!ENTITY secret "not-for-expansion">]>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'<w:body><w:p><w:r><w:t>&secret;</w:t></w:r></w:p></w:body></w:document>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    with pytest.raises(StoryIngestError, match="unsafe XML"):
        StoryIngestService._docx_text(buffer.getvalue())


def test_llm_model_list_request_has_a_fixed_timeout(monkeypatch):
    monkeypatch.setenv("LLM_TIMEOUT", "120")
    seen = {}

    def fake_get(url, **kwargs):
        seen.update(url=url, **kwargs)
        return _Response({"models": [{"name": "gemma4:31b"}]})

    monkeypatch.setattr(requests, "get", fake_get)
    client = LLMClient()
    client.provider = "ollama"
    client.base_url = "http://127.0.0.1:11434"
    assert client.list_models() == ["gemma4:31b"]
    assert seen["url"] == "http://127.0.0.1:11434/api/tags"
    assert seen["timeout"] == 15


def test_market_catalogue_http_uses_https_allowlist_timeout_and_no_redirects(monkeypatch):
    seen = {}

    def fake_get(url, **kwargs):
        seen.update(url=url, **kwargs)
        return _Response({"works": []})

    monkeypatch.setattr(requests, "get", fake_get)
    result = MarketDataService._http_json(
        "https://openlibrary.org/subjects/bedtime.json?limit=10"
    )
    assert result == {"works": []}
    assert seen["timeout"] == 45
    assert seen["allow_redirects"] is False
    assert seen["headers"]["User-Agent"].startswith("TaleForgeStudio/")


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://openlibrary.org/subjects/bedtime.json",
        "https://evil.example/metadata",
        "https://user:password@openlibrary.org/subjects/bedtime.json",
        "https://openlibrary.org:8443/subjects/bedtime.json",
    ],
)
def test_market_catalogue_http_rejects_untrusted_urls_before_network(monkeypatch, url):
    monkeypatch.setattr(
        requests, "get",
        lambda *args, **kwargs: pytest.fail("untrusted URL must not reach the HTTP client"),
    )
    with pytest.raises(ValueError, match="trusted HTTPS"):
        MarketDataService._http_json(url, retries=1)


def test_market_catalogue_http_does_not_follow_redirects(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: _Response(status_code=302))
    with pytest.raises(ValueError, match="redirects are not followed"):
        MarketDataService._http_json(
            "https://openlibrary.org/subjects/bedtime.json", retries=1
        )


def test_ollama_server_lists_models_via_validated_http_client(monkeypatch):
    seen = {}

    def fake_get(url, **kwargs):
        seen.update(url=url, **kwargs)
        return _Response({"models": [{"name": "gemma4:31b"}]})

    monkeypatch.setattr(requests, "get", fake_get)
    server = OllamaServer(binary=Path("/tmp/ollama"), models_dir=Path("/tmp/models"))
    assert server.list_models() == ["gemma4:31b"]
    assert seen["url"] == "http://127.0.0.1:11434/api/tags"
    assert seen["timeout"] == 15
    assert seen["allow_redirects"] is False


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

    def fake_get(url, **kwargs):
        seen.update(url=url, **kwargs)
        return _Response(status_code=204)

    monkeypatch.setattr(requests, "get", fake_get)
    assert PrefectOrchestrationService._prefect_api_reachable(
        "https://prefect.example.test/api"
    ) is True
    assert seen["url"] == "https://prefect.example.test/api/health"
    assert seen["timeout"] == 1.5
    assert seen["allow_redirects"] is False


def test_prefect_health_probe_rejects_non_http_url(monkeypatch):
    monkeypatch.setattr(
        requests, "get",
        lambda *args, **kwargs: pytest.fail("invalid Prefect URL must not reach HTTP client"),
    )
    assert PrefectOrchestrationService._prefect_api_reachable("file:///etc/passwd") is False


def test_remote_inventory_rejects_repo_path_injection(monkeypatch):
    monkeypatch.setattr(
        requests, "get",
        lambda *args, **kwargs: pytest.fail("invalid repository selector must not reach HTTP client"),
    )
    for repository in ("../private", "owner/..", "../attacker/../../private"):
        with pytest.raises(SystemExit) as exc:
            remote_files(repository)
        assert "owner/repository" in str(exc.value)


def test_resolve_hf_revision_accepts_configured_commit_sha_without_network(monkeypatch):
    sha = "A" * 40
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.setenv("HF_TEST_REVISION", sha)

    class NoNetwork:
        def repo_info(self, **kwargs):
            pytest.fail("an explicit immutable SHA does not need a Hub lookup")

    assert resolve_hf_revision(
        "HF_TEST_REVISION", repo_id="org/model", api=NoNetwork()
    ) == sha.lower()


def test_resolve_hf_revision_rejects_branch_name_in_strict_mode(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.setenv("HF_TEST_REVISION", "main")
    with pytest.raises(RuntimeError, match="40-character commit SHA"):
        resolve_hf_revision("HF_TEST_REVISION", repo_id="org/model")


def test_resolve_hf_revision_resolves_latest_hub_sha_once(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.delenv("HF_TEST_REVISION", raising=False)
    expected = "b" * 40

    class FakeAPI:
        def __init__(self):
            self.calls = []

        def repo_info(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(sha=expected)

    api = FakeAPI()
    assert resolve_hf_revision(
        "HF_TEST_REVISION", repo_id="org/model", repo_type="dataset", api=api
    ) == expected
    assert api.calls == [{"repo_id": "org/model", "repo_type": "dataset"}]


def test_resolve_hf_revision_fails_closed_when_hub_does_not_return_sha(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.delenv("HF_TEST_REVISION", raising=False)

    class FakeAPI:
        def repo_info(self, **kwargs):
            return SimpleNamespace(sha="main")

    with pytest.raises(RuntimeError, match="valid commit SHA"):
        resolve_hf_revision("HF_TEST_REVISION", repo_id="org/model", api=FakeAPI())


def test_development_hf_revision_keeps_explicit_default(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "false")
    monkeypatch.delenv("HF_TEST_REVISION", raising=False)
    assert resolve_hf_revision("HF_TEST_REVISION", repo_id="org/model") == "main"


def test_all_hub_file_downloads_are_revision_pinned():
    paths = (
        "app/services/output_history_service.py",
        "app/services/production_lessons_service.py",
        "app/services/writer_feedback_service.py",
        "scripts/references_hf.py",
        "scripts/writer_data_hf.py",
    )
    for relative in paths:
        source = (ROOT / relative).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = (
                node.func.id if isinstance(node.func, ast.Name)
                else node.func.attr if isinstance(node.func, ast.Attribute)
                else ""
            )
            if name in {"hf_hub_download", "snapshot_download"}:
                assert any(keyword.arg == "revision" for keyword in node.keywords), (
                    f"{relative}:{node.lineno} downloads without an immutable revision"
                )


def test_image_engine_passes_immutable_revisions_to_remote_model_loads():
    source = (ROOT / "app/services/image_engine_service.py").read_text(encoding="utf-8")
    assert 'load_kwargs.update(_hf_revision_kwargs(self.model, "HF_IMAGE_MODEL_REVISION"))' in source
    assert '"HF_CONTROLNET_REVISION"' in source
    assert 'adapter_kwargs.update(adapter_revision_kwargs)' in source
    assert 'revision=adapter_revision_kwargs.get("revision")' in source



def test_image_engine_pins_all_remote_lora_sources_to_immutable_revisions():
    source = (ROOT / "app/services/image_engine_service.py").read_text(encoding="utf-8")
    for revision_key in (
        "HF_STYLE_LORA_REVISION",
        "HF_CHARACTER_LORA_REVISION",
        "HF_TURBO_LORA_REVISION",
    ):
        assert revision_key in source
    assert "_lora_load_kwargs(lora, revision_key)" in source
    assert '_lora_load_kwargs(\n                self.turbo_lora,\n                "HF_TURBO_LORA_REVISION",' in source



@pytest.mark.parametrize(
    ("environment_key", "revision"),
    [
        ("HF_STYLE_LORA_REVISION", "a" * 40),
        ("HF_CHARACTER_LORA_REVISION", "b" * 40),
        ("HF_TURBO_LORA_REVISION", "c" * 40),
    ],
)
def test_lora_load_kwargs_pins_remote_repositories(monkeypatch, environment_key, revision):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.setenv(environment_key, revision)

    kwargs = _lora_load_kwargs(
        "org/character-lora",
        environment_key,
        weight_name="adapter.safetensors",
    )

    assert kwargs == {
        "revision": revision,
        "weight_name": "adapter.safetensors",
    }


def test_lora_load_kwargs_does_not_resolve_revisions_for_local_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.delenv("HF_STYLE_LORA_REVISION", raising=False)
    local_lora = tmp_path / "character-lora"
    local_lora.mkdir()

    kwargs = _lora_load_kwargs(
        str(local_lora),
        "HF_STYLE_LORA_REVISION",
        weight_name="adapter.safetensors",
    )

    assert kwargs == {"weight_name": "adapter.safetensors"}


def test_lora_load_kwargs_propagates_strict_revision_resolution_failure(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.delenv("HF_STYLE_LORA_REVISION", raising=False)

    def fail_closed(*args, **kwargs):
        raise RuntimeError("immutable revision resolution failed")

    monkeypatch.setattr(
        "app.services.image_engine_service.resolve_hf_revision",
        fail_closed,
    )
    with pytest.raises(RuntimeError, match="immutable revision resolution failed"):
        _lora_load_kwargs("org/character-lora", "HF_STYLE_LORA_REVISION")
