"""Kaggle research-dataset integration.

Credentials (in priority order):
  1. ``KAGGLE_USERNAME`` + ``KAGGLE_KEY`` environment variables
     (put them in GitHub Secrets / your server env — never in the repo)
  2. an existing ``~/.kaggle/kaggle.json`` or ``$KAGGLE_CONFIG_DIR/kaggle.json``

Nothing here runs at import time, so the platform boots without Kaggle installed
and without credentials.
"""
from __future__ import annotations

import csv
import importlib
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

KAGGLE_API_MODULE = "kaggle.api.kaggle_api_extended"


class KaggleService:
    def __init__(self) -> None:
        self.username = os.getenv("KAGGLE_USERNAME", "").strip()
        self.key = os.getenv("KAGGLE_KEY", "").strip()
        self.api_token = os.getenv("KAGGLE_API_TOKEN", "").strip()
        if not self.api_token and self.key.startswith("KGAT_"):
            self.api_token = self.key
        self.datasets_dir = Path(os.getenv("KAGGLE_DATASET_PATH", "./secure_data/datasets"))
        self.datasets_dir.mkdir(parents=True, exist_ok=True)
        self.config_dir = Path(os.getenv("KAGGLE_CONFIG_DIR", Path.home() / ".kaggle"))

    # ---------------------------------------------------------------- status
    @property
    def credentials_file(self) -> Path:
        return self.config_dir / "kaggle.json"

    def has_env_credentials(self) -> bool:
        return bool((self.username and self.key) or self.api_token)

    def has_file_credentials(self) -> bool:
        return self.credentials_file.exists()

    @staticmethod
    def import_api_class() -> Tuple[Optional[Any], str]:
        """Import the real Kaggle SDK, not the repository's ``kaggle/`` job folder.

        ``find_spec("kaggle")`` can succeed on the local job directory (a namespace
        package) while ``kaggle.api`` does not exist. This import is the only
        honest readiness check.
        """
        try:
            module = importlib.import_module(KAGGLE_API_MODULE)
        except (Exception, SystemExit) as exc:  # kaggle calls sys.exit(1) on import without credentials
            return None, f"{type(exc).__name__}: {exc}"
        api_class = getattr(module, "KaggleApi", None)
        if api_class is None:
            return None, f"{KAGGLE_API_MODULE}.KaggleApi is missing"
        module_file = getattr(module, "__file__", "") or ""
        if module_file:
            project_root = Path(__file__).resolve().parents[2]
            try:
                if Path(module_file).resolve().is_relative_to(project_root / "kaggle"):
                    return None, (
                        "the repository's kaggle/ job folder is shadowing the Kaggle SDK; "
                        "install kaggle>=2.2.5"
                    )
            except (OSError, ValueError):
                pass
        return api_class, ""

    def api_available(self) -> bool:
        api_class, _error = self.import_api_class()
        return api_class is not None

    def configured(self) -> bool:
        """True when the real kaggle.api module imports and credentials exist."""
        if not (self.has_env_credentials() or self.has_file_credentials()):
            return False
        return self.api_available()

    def status(self) -> Dict[str, Any]:
        api_class, package_error = self.import_api_class()
        installed = not package_error
        return {
            "api_module": KAGGLE_API_MODULE,
            "api_class_imported": api_class is not None,
            "package_installed": installed,
            "package_error": package_error,
            "credentials_from_env": self.has_env_credentials(),
            "credentials_from_file": self.has_file_credentials(),
            "configured": self.configured(),
            "datasets_dir": str(self.datasets_dir),
            "datasets_dir_writable": os.access(self.datasets_dir, os.W_OK),
            "hint": (
                "Install kaggle>=2.2.5 and set KAGGLE_USERNAME and KAGGLE_KEY "
                "(or KAGGLE_API_TOKEN) as repository secrets, or drop kaggle.json "
                "into ~/.kaggle/"
            ),
        }

    def probe(self, live: bool = True) -> Dict[str, Any]:
        """Import and authenticate the SDK; optionally make one read-only API call.

        Returns diagnostics only. Credential values are never included.
        """
        api_class, import_error = self.import_api_class()
        result: Dict[str, Any] = {
            "import_ok": api_class is not None,
            "import_error": import_error,
            "auth_ok": False,
            "live_ok": False,
            "error": "",
        }
        if api_class is None:
            return result
        if not (self.has_env_credentials() or self.has_file_credentials()):
            result["error"] = "credentials are not configured"
            return result
        try:
            self.build_kaggle_config()
            api = api_class()
            api.authenticate()
            result["auth_ok"] = True
            if live:
                items = api.dataset_list(page=1, sort_by="hottest")
                result["live_ok"] = True
                result["sample_datasets"] = len(items)
        except Exception as exc:  # noqa: BLE001 - surfaced as a readiness diagnostic
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    # ------------------------------------------------------------ credentials
    def build_kaggle_config(self) -> str:
        """Write credentials or export the API token; return the config path."""
        if self.api_token:
            os.environ["KAGGLE_API_TOKEN"] = self.api_token
            return ""
        if not self.has_env_credentials():
            if self.has_file_credentials():
                self._harden_permissions()
                return str(self.credentials_file)
            raise RuntimeError(
                "Kaggle credentials are not configured. Set KAGGLE_USERNAME and "
                "KAGGLE_KEY, or KAGGLE_API_TOKEN."
            )

        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.credentials_file.write_text(
            json.dumps({"username": self.username, "key": self.key}, indent=2),
            encoding="utf-8",
        )
        self._harden_permissions()
        return str(self.credentials_file)

    def _harden_permissions(self) -> None:
        try:
            self.credentials_file.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except Exception:  # pragma: no cover - e.g. exotic filesystems
            pass

    def _client(self):
        api_class, package_error = self.import_api_class()
        if api_class is None:
            raise RuntimeError(
                "Kaggle is not ready: the kaggle.api SDK could not be imported "
                f"({package_error}). Install kaggle>=2.2.5."
            )
        if not (self.has_env_credentials() or self.has_file_credentials()):
            raise RuntimeError(
                "Kaggle credentials are not configured: set KAGGLE_USERNAME and "
                "KAGGLE_KEY, set KAGGLE_API_TOKEN, or provide ~/.kaggle/kaggle.json."
            )
        self.build_kaggle_config()
        api = api_class()
        api.authenticate()
        return api

    # --------------------------------------------------------------- datasets
    @staticmethod
    def _count_data_rows(paths: List[Path]) -> int:
        """Count real data rows so the intake report never shows a fake zero."""
        total = 0
        for path in paths:
            suffix = path.suffix.lower()
            try:
                if suffix == ".csv":
                    with path.open("r", encoding="utf-8", errors="ignore", newline="") as handle:
                        reader = csv.reader(handle)
                        next(reader, None)
                        total += sum(1 for row in reader if any(str(cell).strip() for cell in row))
                elif suffix == ".jsonl":
                    with path.open("r", encoding="utf-8", errors="ignore") as handle:
                        total += sum(1 for line in handle if line.strip())
                elif suffix == ".json":
                    data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
                    rows = data if isinstance(data, list) else data.get("items") or data.get("data") or []
                    total += len(rows)
            except (OSError, ValueError, TypeError):
                continue
        return total

    def search_datasets(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        api = self._client()
        results = api.dataset_list(search=query, page=1, sort_by="hottest")[:limit]
        items = []
        for item in results:
            items.append(
                {
                    "ref": getattr(item, "ref", None) or f"{item.ref}",
                    "title": getattr(item, "title", ""),
                    "size": getattr(item, "totalBytes", None),
                    "last_updated": str(getattr(item, "lastUpdated", "")),
                    "download_count": getattr(item, "downloadCount", None),
                    "url": f"https://www.kaggle.com/datasets/{getattr(item, 'ref', '')}",
                }
            )
        return items

    def download_dataset(self, dataset_ref: str, unzip: bool = True) -> Dict[str, Any]:
        """Download a dataset and write a manifest so the data is traceable."""
        if not dataset_ref or "/" not in dataset_ref:
            raise ValueError("dataset_ref must look like 'owner/dataset-name'")

        api = self._client()
        target = self.datasets_dir / dataset_ref.replace("/", "__")
        target.mkdir(parents=True, exist_ok=True)

        api.dataset_download_files(dataset_ref, path=str(target), unzip=unzip, quiet=False)

        files = [p for p in target.rglob("*") if p.is_file()]
        manifest = {
            "dataset": dataset_ref,
            "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "unzipped": unzip,
            "file_count": len(files),
            "total_bytes": sum(p.stat().st_size for p in files),
            "rows": self._count_data_rows(files),
            "files": [str(p.relative_to(target)) for p in files][:200],
            "file_paths": [str(p) for p in files][:200],
            "target": str(target),
            "notice": "Research/reference data only — never commit this folder.",
        }
        (target / "_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return manifest

    def list_local(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for manifest_path in sorted(self.datasets_dir.glob("*/_manifest.json")):
            try:
                items.append(json.loads(manifest_path.read_text(encoding="utf-8")))
            except Exception:
                continue
        return items
