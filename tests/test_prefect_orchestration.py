"""Prefect adapter invariants with no Prefect server or GitHub Actions."""
from __future__ import annotations

import sys
import types

import pytest

from app.services.prefect_orchestration_service import PrefectOrchestrationService


def test_sequential_fallback_runs_named_stages_in_order(monkeypatch):
    monkeypatch.setenv("TALEFORGE_ORCHESTRATION", "sequential")
    events = []
    results = PrefectOrchestrationService.run(
        flow_name="test-flow",
        stages=[
            ("market", lambda: events.append("market") or {"score": 1}),
            ("write", lambda: events.append("write") or {"pages": 24}),
            ("proofread", lambda: events.append("proofread") or {"passed": True}),
        ],
    )
    assert events == ["market", "write", "proofread"]
    assert list(results) == ["market", "write", "proofread"]
    assert results["proofread"]["passed"] is True


def test_failed_stage_stops_later_stages(monkeypatch):
    monkeypatch.setenv("TALEFORGE_ORCHESTRATION", "sequential")
    events = []

    def fail():
        events.append("visual-review")
        raise RuntimeError("visual review rejected the illustrations")

    with pytest.raises(RuntimeError, match="visual review rejected"):
        PrefectOrchestrationService.run(
            flow_name="test-fail-closed",
            stages=[
                ("art", lambda: events.append("art")),
                ("visual_review", fail),
                ("layout", lambda: events.append("layout")),
            ],
        )
    assert events == ["art", "visual-review"]


def test_duplicate_stage_names_are_rejected(monkeypatch):
    monkeypatch.setenv("TALEFORGE_ORCHESTRATION", "sequential")
    with pytest.raises(ValueError, match="unique"):
        PrefectOrchestrationService.run(
            flow_name="test-duplicate",
            stages=[("art", lambda: None), ("art", lambda: None)],
        )



def test_prefect_rejects_non_http_api_url_before_request(monkeypatch):
    prefect = types.ModuleType("prefect")
    prefect.__path__ = []

    def fake_flow(*args, **kwargs):
        return None

    def fake_task(*args, **kwargs):
        return None

    prefect.flow = fake_flow
    prefect.task = fake_task
    runners = types.ModuleType("prefect.task_runners")
    runners.ThreadPoolTaskRunner = type("ThreadPoolTaskRunner", (), {})
    prefect.task_runners = runners
    monkeypatch.setitem(sys.modules, "prefect", prefect)
    monkeypatch.setitem(sys.modules, "prefect.task_runners", runners)
    monkeypatch.setenv("PREFECT_API_URL", "file:///etc/passwd")

    assert PrefectOrchestrationService._prefect_available() is False


def test_prefect_rejects_credentials_in_api_url_before_request(monkeypatch):
    prefect = types.ModuleType("prefect")
    prefect.__path__ = []

    def fake_flow(*args, **kwargs):
        return None

    def fake_task(*args, **kwargs):
        return None

    prefect.flow = fake_flow
    prefect.task = fake_task
    runners = types.ModuleType("prefect.task_runners")
    runners.ThreadPoolTaskRunner = type("ThreadPoolTaskRunner", (), {})
    prefect.task_runners = runners
    monkeypatch.setitem(sys.modules, "prefect", prefect)
    monkeypatch.setitem(sys.modules, "prefect.task_runners", runners)
    monkeypatch.setenv("PREFECT_API_URL", "https://user:pass@example.invalid:4200/api")

    assert PrefectOrchestrationService._prefect_available() is False
