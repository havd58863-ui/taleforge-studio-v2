"""Provider contracts: a missing credential fails loudly and never dials out."""
from __future__ import annotations

import json
import os

import pytest

from app.services.kaggle_service import KaggleService
from app.services.llm_client import LLMClient, LLMError, is_retryable_error
from app.services.writer_feedback_service import WriterFeedbackService

CREDENTIAL_VARS = (
    "LLM_PROVIDER",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_API_KEY",
    "HF_TOKEN",
    "KAGGLE_USERNAME",
    "KAGGLE_KEY",
    "KAGGLE_API_TOKEN",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    for name in CREDENTIAL_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KAGGLE_CONFIG_DIR", str(tmp_path / "kaggle"))
    monkeypatch.setenv("KAGGLE_DATASET_PATH", str(tmp_path / "datasets"))
    yield


def test_llm_without_configuration_refuses_before_any_request():
    client = LLMClient()

    assert client.available is False
    with pytest.raises(LLMError) as error:
        client.complete("system", "user")
    assert "not configured" in str(error.value)


def test_llm_lists_no_models_for_a_remote_provider():
    os.environ["LLM_PROVIDER"] = "huggingface"
    client = LLMClient()

    assert client.list_models() == [], "only Ollama exposes a local model list"


@pytest.mark.parametrize(
    ("status", "retryable"),
    [(400, False), (401, False), (403, False), (404, False), (429, True), (500, True), (503, True)],
)
def test_only_transient_statuses_are_retried(status, retryable):
    error = RuntimeError("provider")
    error.response = type("Response", (), {"status_code": status})()
    assert is_retryable_error(error) is retryable


def test_a_status_less_transport_error_is_retried_and_a_programming_error_is_not():
    import requests

    assert is_retryable_error(requests.exceptions.ConnectionError("reset")) is True
    assert is_retryable_error(requests.exceptions.ReadTimeout("slow")) is True
    assert is_retryable_error(ValueError("bad payload")) is False


def test_kaggle_refuses_to_build_a_config_without_credentials():
    service = KaggleService()

    assert service.has_env_credentials() is False
    assert service.configured() is False
    with pytest.raises(RuntimeError) as error:
        service.build_kaggle_config()
    message = str(error.value)
    assert "KAGGLE_USERNAME" in message and "KAGGLE_KEY" in message


def test_kaggle_status_never_echoes_the_credential_value():
    os.environ["KAGGLE_USERNAME"] = "someone"
    os.environ["KAGGLE_KEY"] = "0123456789abcdef-secret-value"
    service = KaggleService()

    report = json.dumps(service.status())

    assert "0123456789abcdef-secret-value" not in report
    assert service.has_env_credentials() is True


def test_a_kgat_key_is_used_as_an_api_token_without_writing_a_file():
    os.environ["KAGGLE_KEY"] = "KGAT_abcdef"
    service = KaggleService()

    path = service.build_kaggle_config()

    assert service.api_token == "KGAT_abcdef"
    assert path == ""
    assert os.environ["KAGGLE_API_TOKEN"] == "KGAT_abcdef"
    assert not service.credentials_file.exists()


def test_huggingface_upload_without_a_token_reports_and_stops():
    service = WriterFeedbackService()

    result = service.upload("owner/dataset")

    assert result["uploaded"] is False
    assert result["reason"] == "HF_TOKEN is not set"
