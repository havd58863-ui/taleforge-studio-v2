"""A job written to disk must survive a restart and be run exactly once."""
from __future__ import annotations

import json
import os
import time

import pytest

from app import create_app
from app.config import TestingConfig
from app.services.job_service import JobManager


class RecordingJobManager(JobManager):
    """Records which jobs the queue decided to run, without running them."""

    def __init__(self, app, *args, **kwargs) -> None:
        self.ran: list[str] = []
        super().__init__(app, *args, **kwargs)

    def _run(self, job_id: str) -> None:
        self.ran.append(job_id)


@pytest.fixture()
def app(tmp_path):
    job_dir = tmp_path / "jobs"

    class _Config(TestingConfig):
        STUDIO_JOB_DIR = str(job_dir)
        OUTPUT_DIR = str(tmp_path / "output")
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'studio.db'}"

    application = create_app(_Config)
    application.config["JOB_DIR_FOR_TEST"] = str(job_dir)
    return application


def _write_job(app, job_id: str, status: str, created_at: str = "2026-01-01T00:00:00+00:00") -> None:
    record = {
        "id": job_id,
        "action": "prepare_book",
        "project_id": "p1",
        "params": {},
        "status": status,
        "progress": 0,
        "message": status,
        "created_at": created_at,
        "started_at": None,
        "finished_at": None,
        "result": None,
        "error": None,
        "log_path": str(app.config["JOB_DIR_FOR_TEST"]) + f"/{job_id}.log",
        "log_tail": [],
    }
    path = app.config["JOB_DIR_FOR_TEST"]
    with open(f"{path}/{job_id}.json", "w", encoding="utf-8") as handle:
        json.dump(record, handle)


def _wait_for_runs(manager: RecordingJobManager, expected: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and len(manager.ran) < expected:
        time.sleep(0.01)


def test_a_queued_job_is_resumed_after_a_restart(app):
    os.makedirs(app.config["JOB_DIR_FOR_TEST"], exist_ok=True)
    _write_job(app, "job-queued", "queued")

    manager = RecordingJobManager(app)

    _wait_for_runs(manager, 1)
    assert manager.ran == ["job-queued"]


def test_a_running_job_is_marked_interrupted_and_not_rerun(app):
    os.makedirs(app.config["JOB_DIR_FOR_TEST"], exist_ok=True)
    _write_job(app, "job-running", "running")

    manager = RecordingJobManager(app)

    assert manager.get("job-running")["status"] == "interrupted"
    assert manager.ran == []


def test_only_one_worker_claims_a_queued_job(app):
    os.makedirs(app.config["JOB_DIR_FOR_TEST"], exist_ok=True)
    _write_job(app, "job-shared", "queued")

    first = RecordingJobManager(app)
    second = RecordingJobManager(app)

    _wait_for_runs(first, 1)
    assert first.ran == ["job-shared"]
    assert second.ran == [], "the second worker must skip a job another worker claimed"


def test_resuming_queued_jobs_can_be_switched_off(app):
    os.makedirs(app.config["JOB_DIR_FOR_TEST"], exist_ok=True)
    _write_job(app, "job-queued", "queued")
    app.config["STUDIO_JOB_RESUME_QUEUED"] = False

    manager = RecordingJobManager(app)

    assert manager.ran == []
    assert manager.get("job-queued")["status"] == "queued"


def test_records_beyond_the_retention_limit_are_removed(app):
    os.makedirs(app.config["JOB_DIR_FOR_TEST"], exist_ok=True)
    for index in range(5):
        _write_job(app, f"job-{index}", "succeeded", created_at=f"2026-01-0{index + 1}T00:00:00+00:00")
    app.config["STUDIO_JOB_RETENTION"] = 2

    manager = RecordingJobManager(app)

    assert sorted(record["id"] for record in manager.list()) == ["job-3", "job-4"]
    remaining = sorted(name for name in os.listdir(app.config["JOB_DIR_FOR_TEST"]) if name.endswith(".json"))
    assert remaining == ["job-3.json", "job-4.json"]


def test_a_queued_job_is_never_pruned(app):
    os.makedirs(app.config["JOB_DIR_FOR_TEST"], exist_ok=True)
    for index in range(3):
        _write_job(app, f"job-{index}", "succeeded", created_at=f"2026-01-0{index + 1}T00:00:00+00:00")
    _write_job(app, "job-waiting", "queued", created_at="2025-01-01T00:00:00+00:00")
    app.config["STUDIO_JOB_RETENTION"] = 1
    app.config["STUDIO_JOB_RESUME_QUEUED"] = False

    manager = RecordingJobManager(app)

    assert manager.get("job-waiting") is not None
    assert len(manager.list()) == 2
