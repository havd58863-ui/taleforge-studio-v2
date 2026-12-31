"""Durable, sequential background jobs for the mobile studio dashboard."""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.services.studio_service import StudioError, StudioService


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobManager:
    """One worker keeps Gemma/ComfyUI/prepress jobs serialized on a 15 GB GPU."""

    def __init__(self, app) -> None:
        self.app = app
        self.root = Path(app.config.get("STUDIO_JOB_DIR") or Path(app.config["OUTPUT_DIR"]) / "studio_jobs")
        self.root.mkdir(parents=True, exist_ok=True)
        backup = app.config.get("STUDIO_BACKUP_DIR")
        self.backup_root = Path(backup) / "jobs" if backup else None
        self.retention = max(1, int(app.config.get("STUDIO_JOB_RETENTION") or 200))
        self.resume_queued = bool(app.config.get("STUDIO_JOB_RESUME_QUEUED", True))
        self.stale_claim_seconds = max(0, int(app.config.get("STUDIO_JOB_STALE_CLAIM_SECONDS") or 900))
        self._lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="taleforge-job")
        self._load()

    def _load(self) -> None:
        resumed: List[str] = []
        for path in sorted(self.root.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            job_id = str(record.get("id") or path.stem)
            if record.get("status") == "running":
                record["status"] = "interrupted"
                record["error"] = "server restarted while this job was running"
                self._write(record)
                self._release(job_id)
            if record.get("status") == "queued":
                resumed.append(job_id)
            self._jobs[job_id] = record
        self._prune()
        if self.resume_queued:
            for job_id in resumed:
                if not self._claim(job_id) and not self._reclaim_stale(job_id):
                    continue
                try:
                    self._executor.submit(self._run, job_id)
                except RuntimeError:
                    self._release(job_id)

    def _claim_path(self, job_id: str) -> Path:
        return self.root / f"{job_id}.claim"

    def _claim(self, job_id: str) -> bool:
        """Claim a queued job so a second worker on the same directory skips it."""
        try:
            descriptor = os.open(self._claim_path(job_id), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        except OSError:
            return False
        os.close(descriptor)
        return True

    def _reclaim_stale(self, job_id: str) -> bool:
        """Adopt a claim left behind by a process that died before the job ran.

        A queued record has no owner: either a worker is about to start it (a
        fresh claim) or the claimant died (a stale one). Renaming the claim is
        atomic, so only one process can adopt it and the job still runs once.
        """
        claim = self._claim_path(job_id)
        try:
            age = time.time() - claim.stat().st_mtime
        except OSError:
            return self._claim(job_id)
        if age < self.stale_claim_seconds:
            return False
        parked = claim.parent / f"{claim.name}.stale"
        try:
            claim.rename(parked)
        except OSError:
            return False
        adopted = self._claim(job_id)
        try:
            parked.unlink()
        except OSError:
            pass
        return adopted

    def _release(self, job_id: str) -> None:
        try:
            self._claim_path(job_id).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def _prune(self) -> None:
        """Keep the newest ``retention`` records; drop the files of the rest."""
        finished = [
            name for name, record in self._jobs.items()
            if record.get("status") not in {"queued", "running"}
        ]
        ordered = sorted(finished, key=lambda name: self._jobs[name].get("created_at", ""), reverse=True)
        for job_id in ordered[self.retention:]:
            record = self._jobs.pop(job_id, None)
            if record is None:
                continue
            for path in (
                self._path(job_id),
                Path(str(record.get("log_path") or "")),
                self._claim_path(job_id),
            ):
                if not str(path) or str(path) == ".":
                    continue
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    def _path(self, job_id: str) -> Path:
        return self.root / f"{job_id}.json"

    def _write(self, record: Dict[str, Any]) -> None:
        path = self._path(record["id"])
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
        if self.backup_root:
            try:
                self.backup_root.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, self.backup_root / path.name)
            except OSError:
                pass

    def _log(self, record: Dict[str, Any], line: str) -> None:
        timestamp = _now()
        text = f"[{timestamp}] {line}"
        log_path = Path(record["log_path"])
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")
        with self._lock:
            tail = record.setdefault("log_tail", [])
            tail.append(text)
            record["log_tail"] = tail[-120:]
            self._write(record)

    def _progress(self, record: Dict[str, Any], percent: int, message: str) -> None:
        with self._lock:
            record["progress"] = max(0, min(100, int(percent)))
            record["message"] = message
            self._write(record)

    def submit(self, action: str, project_id: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        job_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
        log_path = self.root / f"{job_id}.log"
        record = {
            "id": job_id,
            "action": action,
            "project_id": project_id,
            "params": params or {},
            "status": "queued",
            "progress": 0,
            "message": "queued",
            "created_at": _now(),
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": None,
            "log_path": str(log_path),
            "log_tail": [],
        }
        with self._lock:
            self._jobs[job_id] = record
            self._write(record)
            self._claim(job_id)
            self._prune()
        try:
            self._executor.submit(self._run, job_id)
        except RuntimeError:
            self._release(job_id)
            raise
        return self.get(job_id)

    def _read(self, job_id: str) -> Optional[Dict[str, Any]]:
        try:
            return json.loads(self._path(job_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _run(self, job_id: str) -> None:
        with self._lock:
            record = self._jobs.get(job_id)
        if record is None:
            self._release(job_id)
            return
        on_disk = self._read(job_id)
        if on_disk is None or on_disk.get("status") != "queued":
            # Another process already ran this job; running it again would
            # duplicate the work and the output files.
            self._release(job_id)
            return
        record.update({"status": "running", "started_at": _now(), "progress": 5, "message": "running"})
        with self._lock:
            self._write(record)
        try:
            with self.app.app_context():
                result = StudioService().execute_job(
                    record["action"],
                    record["project_id"],
                    record.get("params") or {},
                    lambda line: self._log(record, line),
                    lambda percent, message: self._progress(record, percent, message),
                )
            record.update({
                "status": "succeeded",
                "progress": 100,
                "message": "done",
                "finished_at": _now(),
                "result": result,
            })
        except StudioError as exc:
            record.update({
                "status": "failed",
                "progress": 100,
                "message": exc.code,
                "error": str(exc),
                "finished_at": _now(),
            })
            self._log(record, f"ERROR {exc.code}: {exc}")
        except Exception as exc:  # pragma: no cover - defensive
            record.update({
                "status": "failed",
                "progress": 100,
                "message": "job_failed",
                "error": str(exc),
                "finished_at": _now(),
            })
            self._log(record, f"ERROR: {exc}")
        try:
            with self._lock:
                self._write(record)
        finally:
            with self._lock:
                self._release(job_id)
                self._prune()

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            record = self._jobs.get(job_id)
            return dict(record) if record else None

    def list(self, project_id: Optional[str] = None, limit: int = 25) -> List[Dict[str, Any]]:
        with self._lock:
            records = [
                dict(record) for record in self._jobs.values()
                if not project_id or record.get("project_id") == project_id
            ]
        records.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return records[:limit]
