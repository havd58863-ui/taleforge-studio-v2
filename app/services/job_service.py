"""Durable, sequential background jobs for the mobile studio dashboard."""
from __future__ import annotations

import json
import shutil
import threading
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
        self._lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="taleforge-job")
        self._load()

    def _load(self) -> None:
        for path in sorted(self.root.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            job_id = str(record.get("id") or path.stem)
            if record.get("status") == "running":
                record["status"] = "interrupted"
                record["error"] = "server restarted while this job was running"
            self._jobs[job_id] = record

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
        self._executor.submit(self._run, job_id)
        return self.get(job_id)

    def _run(self, job_id: str) -> None:
        with self._lock:
            record = self._jobs.get(job_id)
        if record is None:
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
        with self._lock:
            self._write(record)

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
