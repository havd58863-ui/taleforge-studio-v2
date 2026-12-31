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


# --- claims: crash recovery and cross-process execution --------------------

def _claim(job_dir, job_id: str, age_seconds: float = 0) -> None:
    path = os.path.join(str(job_dir), f"{job_id}.claim")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("")
    if age_seconds:
        stamp = time.time() - age_seconds
        os.utime(path, (stamp, stamp))


def _job_dir(app) -> str:
    return app.config["JOB_DIR_FOR_TEST"]


def test_a_queued_job_with_a_stale_claim_is_resumed(app):
    """A process that died after claiming but before running must not strand it."""
    _write_job(app, "queued-stale", "queued")
    _claim(_job_dir(app), "queued-stale", age_seconds=7200)

    manager = RecordingJobManager(app)
    deadline = time.time() + 5
    while time.time() < deadline and not manager.ran:
        time.sleep(0.05)

    assert manager.ran == ["queued-stale"]


def test_a_queued_job_with_a_fresh_claim_is_left_to_its_owner(app):
    """A live worker may be starting the job; a second one must not race it."""
    _write_job(app, "queued-fresh", "queued")
    _claim(_job_dir(app), "queued-fresh", age_seconds=0)

    manager = RecordingJobManager(app)
    time.sleep(0.5)

    assert manager.ran == []
    assert manager.get("queued-fresh")["status"] == "queued"


def test_restart_marks_a_running_job_interrupted_and_drops_its_claim(app):
    _write_job(app, "running-1", "running")
    _claim(_job_dir(app), "running-1", age_seconds=5)

    manager = RecordingJobManager(app)

    assert manager.get("running-1")["status"] == "interrupted"
    assert manager.get("running-1")["error"].startswith("server restarted")
    assert not os.path.exists(os.path.join(_job_dir(app), "running-1.claim"))


def test_pruning_never_drops_a_queued_or_running_record(tmp_path):
    job_dir = tmp_path / "jobs"

    class _Config(TestingConfig):
        STUDIO_JOB_DIR = str(job_dir)
        OUTPUT_DIR = str(tmp_path / "output")
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'studio.db'}"
        STUDIO_JOB_RETENTION = 1

    application = create_app(_Config)
    application.config["JOB_DIR_FOR_TEST"] = str(job_dir)
    _write_job(application, "done-old", "succeeded", created_at="2026-01-01T00:00:00+00:00")
    _write_job(application, "done-new", "succeeded", created_at="2026-01-02T00:00:00+00:00")
    _write_job(application, "still-queued", "queued", created_at="2026-01-03T00:00:00+00:00")

    manager = RecordingJobManager(application)

    assert manager.get("still-queued") is not None
    assert manager.get("done-new") is not None
    assert manager.get("done-old") is None
    assert not os.path.exists(os.path.join(str(job_dir), "done-old.json"))


_WORKER = """
import os, sys, time
from flask import Flask
from app.services.job_service import JobManager

root, marker = sys.argv[1], sys.argv[2]

class Recorder(JobManager):
    def _run(self, job_id):
        with open(marker, "a", encoding="utf-8") as handle:
            handle.write(job_id + os.linesep)

app = Flask(__name__)
app.config.update(STUDIO_JOB_DIR=root, OUTPUT_DIR=root, TESTING=True, SECRET_KEY="x" * 48)
manager = Recorder(app)
deadline = time.time() + 3
while time.time() < deadline:
    if manager.get("shared") and manager.get("shared")["status"] in {"succeeded", "failed"}:
        break
    time.sleep(0.05)
"""


def test_two_operating_system_processes_run_the_job_once(app, tmp_path):
    """The claim must hold across processes, not just across threads."""
    import subprocess
    import sys

    job_dir = _job_dir(app)
    _write_job(app, "shared", "queued")
    _claim(job_dir, "shared", age_seconds=7200)
    marker = tmp_path / "executions.txt"
    script = tmp_path / "worker.py"
    script.write_text(_WORKER, encoding="utf-8")

    root = str(__import__("pathlib").Path(__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": root}
    processes = [
        subprocess.Popen([sys.executable, str(script), job_dir, str(marker)], env=env)
        for _ in range(2)
    ]
    for process in processes:
        assert process.wait(timeout=60) == 0

    executions = marker.read_text(encoding="utf-8").split()
    assert executions == ["shared"]


def test_a_record_already_finished_on_disk_is_not_executed_again(tmp_path):
    """A stale in-memory view must not re-run work another process completed."""
    job_dir = tmp_path / "jobs"
    studio_dir = tmp_path / "studio"

    class _Config(TestingConfig):
        STUDIO_JOB_DIR = str(job_dir)
        STUDIO_DIR = str(studio_dir)
        OUTPUT_DIR = str(tmp_path / "output")
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'studio.db'}"

    application = create_app(_Config)
    (studio_dir / "demo").mkdir(parents=True, exist_ok=True)
    manager = JobManager(application)
    record = manager.submit("noop", "demo", {})
    deadline = time.time() + 20
    while time.time() < deadline and manager.get(record["id"])["status"] != "succeeded":
        time.sleep(0.05)
    log_path = os.path.join(str(job_dir), f"{record['id']}.log")
    first = open(log_path, encoding="utf-8").read().count("noop job completed")
    assert first == 1

    with manager._lock:  # simulate a stale in-memory copy of the record
        manager._jobs[record["id"]]["status"] = "queued"
    manager._run(record["id"])

    assert open(log_path, encoding="utf-8").read().count("noop job completed") == 1
