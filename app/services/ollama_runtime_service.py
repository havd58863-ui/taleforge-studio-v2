"""Portable Ollama runtime for Kaggle GPU jobs.

The model shelf is a read-only Kaggle dataset. Ollama writes lock files and
manifests next to its model store, so the runtime builds a writable tree under
``/kaggle/temp``: manifests are copied, blobs are symlinked back to the shelf.
This avoids both read-only write failures and an 8 GB re-download on every run.

The runtime keeps its filesystem/process layer on the standard library. Its
HTTP calls use the Requests dependency already included in the core requirements.
"""
from __future__ import annotations

import gc
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from urllib.parse import urlsplit

import requests
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

DEFAULT_MODEL = "gemma4:31b-it-q4_K_M"
DEFAULT_MODELS_DIR = Path("/kaggle/temp/ollama_models")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 11434


@dataclass
class ShelfLayout:
    root: Path
    binary: Path
    manifests: Path
    blobs: Path
    model: str = DEFAULT_MODEL

    def to_dict(self) -> Dict[str, Any]:
        return {
            "root": str(self.root),
            "binary": str(self.binary),
            "manifests": str(self.manifests),
            "blobs": str(self.blobs),
            "model": self.model,
        }


@dataclass
class PreparedTree:
    models_dir: Path
    manifests: int
    blobs: int
    bytes: int
    binary: Path
    reused_blobs: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "models_dir": str(self.models_dir),
            "manifests": self.manifests,
            "blobs": self.blobs,
            "bytes": self.bytes,
            "binary": str(self.binary),
            "reused_blobs": self.reused_blobs,
        }


@dataclass
class GPUDevice:
    index: int
    name: str
    memory_mb: int

    def to_dict(self) -> Dict[str, Any]:
        return {"index": self.index, "name": self.name, "memory_mb": self.memory_mb}


@dataclass
class GPUPlan:
    devices: List[GPUDevice] = field(default_factory=list)
    writer_visible: str = ""
    art_visible: str = ""
    visual_visible: str = ""
    dual: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.devices)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "devices": [device.to_dict() for device in self.devices],
            "count": self.count,
            "writer_visible": self.writer_visible,
            "art_visible": self.art_visible,
            "visual_visible": self.visual_visible,
            "dual": self.dual,
            "notes": self.notes,
        }


def _first_existing(candidates: Iterable[Path]) -> Optional[Path]:
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _archive_extract_root() -> Path:
    configured = os.getenv("TALEFORGE_OLLAMA_SHELF_EXTRACT", "").strip()
    if configured:
        return Path(configured)
    if Path("/kaggle/temp").is_dir():
        return Path("/kaggle/temp/ollama_shelf")
    return Path(tempfile.mkdtemp(prefix="taleforge-ollama-shelf-"))


def _materialize_shelf_archive(archive: Path) -> Path:
    """Kaggle datasets are flat, so the shelf ships as one tar archive."""
    target = _archive_extract_root()
    marker = target / ".shelf-ready"
    if not marker.exists():
        target.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive, "r:*") as bundle:
            bundle.extractall(target, filter="data")
        marker.write_text(archive.name, encoding="utf-8")
    return target


def discover_shelf(
    input_root: Path = Path("/kaggle/input"),
    shelf_hint: Optional[str] = None,
    model: str = DEFAULT_MODEL,
) -> ShelfLayout:
    """Find a mounted Ollama shelf.

    Accepted layouts::

        <shelf>/ollama + <shelf>/manifests + <shelf>/blobs
        <shelf>/bin/ollama + <shelf>/models/manifests + <shelf>/models/blobs
        <shelf>/ollama/manifests + <shelf>/ollama/blobs

    ``shelf_hint`` may be a Kaggle dataset slug or an absolute path.
    """
    roots: List[Path] = []
    if shelf_hint:
        hinted = Path(shelf_hint)
        if hinted.is_absolute() and hinted.exists():
            roots.append(hinted)
        else:
            roots.extend(sorted(input_root.glob(f"*{shelf_hint}*")))
    if input_root.exists():
        roots.extend(sorted(path for path in input_root.iterdir() if path.is_dir()))
    for root in roots:
        candidates = [root, root / "ollama", root / "models", root / "ollama" / "models"]
        for candidate in candidates:
            manifests = _first_existing([candidate / "manifests", candidate / "models" / "manifests"])
            blobs = _first_existing([candidate / "blobs", candidate / "models" / "blobs"])
            binary = _first_existing([
                candidate / "ollama",
                candidate / "bin" / "ollama",
                candidate / "ollama" / "ollama",
            ])
            if manifests and blobs and binary:
                return ShelfLayout(
                    root=root,
                    binary=binary,
                    manifests=manifests,
                    blobs=blobs,
                    model=model,
                )
    for root in roots:
        for archive in sorted(root.glob("*.tar")):
            try:
                extracted = _materialize_shelf_archive(archive)
                return discover_shelf(extracted, None, model)
            except (FileNotFoundError, tarfile.TarError):
                continue
    raise FileNotFoundError(
        "Ollama shelf not found. Attach a Kaggle dataset with ollama/manifests, "
        "ollama/blobs and the portable ollama binary."
    )


def _repair_flat_symlinks(root: Path) -> None:
    """Kaggle's archive extraction turns symlinks into empty regular files."""
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.stat().st_size:
            continue
        candidates = [
            item for item in path.parent.iterdir()
            if item.is_file()
            and not item.is_symlink()
            and item.name.startswith(path.name + ".")
            and item.stat().st_size > 0
        ]
        if candidates:
            target = max(candidates, key=lambda item: item.name)
            path.unlink()
            path.symlink_to(target.name)


def _executable_binary(binary: Path, models_dir: Path) -> Path:
    """Kaggle's read-only mount drops the executable bit; stage a runnable copy."""
    if os.access(binary, os.X_OK):
        return binary
    runtime = models_dir.parent / "ollama_runtime"
    target = runtime / "bin" / "ollama"
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copyfile(binary, target)
    target.chmod(0o755)
    source_lib = binary.parent.parent / "lib" / "ollama"
    target_lib = runtime / "lib" / "ollama"
    if source_lib.is_dir():
        if not target_lib.exists():
            shutil.copytree(source_lib, target_lib)
        _repair_flat_symlinks(target_lib)
        for item in target_lib.rglob("*"):
            if item.is_file():
                item.chmod(item.stat().st_mode | 0o111)
    return target


def prepare_model_tree(
    shelf: ShelfLayout,
    models_dir: Path = DEFAULT_MODELS_DIR,
    copy_manifests: bool = True,
) -> PreparedTree:
    """Build a writable Ollama model tree without copying the large blobs."""
    models_dir = Path(models_dir)
    target_manifests = models_dir / "manifests"
    target_blobs = models_dir / "blobs"
    target_manifests.mkdir(parents=True, exist_ok=True)
    target_blobs.mkdir(parents=True, exist_ok=True)

    manifest_count = 0
    if copy_manifests:
        for source in sorted(shelf.manifests.rglob("*")):
            relative = source.relative_to(shelf.manifests)
            destination = target_manifests / relative
            if source.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            manifest_count += 1

    blob_count = 0
    reused = 0
    total_bytes = 0
    for source in sorted(shelf.blobs.iterdir()):
        if not source.is_file():
            continue
        destination = target_blobs / source.name
        if destination.is_symlink() or destination.exists():
            reused += 1
        else:
            os.symlink(source.resolve(), destination)
        blob_count += 1
        try:
            total_bytes += source.stat().st_size
        except OSError:
            pass

    return PreparedTree(
        models_dir=models_dir,
        manifests=manifest_count,
        blobs=blob_count,
        bytes=total_bytes,
        binary=_executable_binary(shelf.binary, models_dir),
        reused_blobs=reused,
    )


def inspect_gpus() -> List[GPUDevice]:
    """Read GPU order from nvidia-smi; the index is the CUDA_VISIBLE_DEVICES key."""
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    devices: List[GPUDevice] = []
    if result.returncode != 0:
        return devices
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            devices.append(GPUDevice(int(parts[0]), parts[1], int(float(parts[2]))))
        except ValueError:
            continue
    return sorted(devices, key=lambda device: device.index)


def plan_gpus(dual: bool = False) -> GPUPlan:
    """Choose a strict sequential plan; optional dual-T4 isolation.

    On a single 16 GB card all phases run sequentially on GPU 0. With two cards
    and ``dual=True`` the writer/visual phases use GPU 0 while SDXL uses GPU 1,
    but the phases still never overlap.
    """
    devices = inspect_gpus()
    plan = GPUPlan(devices=devices)
    if not devices:
        plan.notes.append("nvidia-smi found no GPU; CPU fallback is not production-safe")
        return plan
    plan.notes.append(
        "nvidia-smi order: " + ", ".join(f"{d.index}:{d.name}:{d.memory_mb}MB" for d in devices)
    )
    # gemma4:31b (~20 GB) does not fit one 16 GB T4: text phases span two cards.
    text_gpus = "0,1" if len(devices) >= 2 else "0"
    plan.writer_visible = text_gpus
    plan.visual_visible = text_gpus
    plan.art_visible = "1" if dual and len(devices) >= 2 else "0"
    plan.dual = bool(dual and len(devices) >= 2)
    if plan.dual:
        plan.notes.append("dual-GPU isolation enabled: writer/visual=0,1, SDXL=1")
    else:
        plan.notes.append("strict single-GPU sequence: writer -> unload -> SDXL -> release -> visual")
    return plan


def cleanup_cuda() -> None:
    """Drop cached allocations after a phase; safe on CPU-only hosts."""
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass


@dataclass
class OllamaServer:
    binary: Path
    models_dir: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    model: str = DEFAULT_MODEL
    gpu_visible: str = "0"
    log_path: Optional[Path] = None
    process: Optional[subprocess.Popen] = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def environment(self) -> Dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "OLLAMA_MODELS": str(self.models_dir),
                "OLLAMA_HOST": f"{self.host}:{self.port}",
                "OLLAMA_KV_CACHE_TYPE": "q8_0",
                "OLLAMA_NUM_PARALLEL": "1",
                "OLLAMA_MAX_LOADED_MODELS": "1",
                "OLLAMA_KEEP_ALIVE": "30m",
                "OLLAMA_LOAD_TIMEOUT": "10m",
                "OLLAMA_FLASH_ATTENTION": "1",
            }
        )
        if self.gpu_visible:
            env["CUDA_VISIBLE_DEVICES"] = self.gpu_visible
            env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
        return env

    def start(self, timeout: float = 120.0) -> "OllamaServer":
        if self.process is not None and self.process.poll() is None:
            return self
        command = [str(self.binary), "serve"]
        stdout = subprocess.DEVNULL
        stderr = subprocess.DEVNULL
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.log_path.open("a", encoding="utf-8")
            stdout = handle
            stderr = handle
        self.process = subprocess.Popen(
            command,
            env=self.environment(),
            stdout=stdout,
            stderr=stderr,
        )
        self.wait_ready(timeout)
        return self

    def _validated_base_url(self) -> str:
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Ollama host must be a plain HTTP or HTTPS authority")
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("Ollama host contains an invalid port") from exc
        return self.base_url

    def wait_ready(self, timeout: float = 120.0) -> None:
        base_url = self._validated_base_url()
        deadline = time.time() + timeout
        last_error: Optional[Exception] = None
        while time.time() < deadline:
            if self.process is not None and self.process.poll() is not None:
                raise RuntimeError(f"ollama serve exited with {self.process.returncode}")
            try:
                response = requests.get(f"{base_url}/api/tags", timeout=3, allow_redirects=False)
                if response.status_code == 200:
                    return
                last_error = requests.HTTPError(f"unexpected Ollama readiness status: {response.status_code}")
            except requests.RequestException as exc:
                last_error = exc
            time.sleep(1.0)
        raise TimeoutError(f"ollama did not become ready: {last_error}")

    def list_models(self) -> List[str]:
        response = requests.get(
            f"{self._validated_base_url()}/api/tags",
            timeout=15,
            allow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
        return [
            str(item.get("name") or item.get("model") or "")
            for item in payload.get("models", [])
            if item
        ]

    def require_model(self, model: Optional[str] = None) -> None:
        wanted = model or self.model
        models = self.list_models()
        if wanted not in models:
            raise RuntimeError(
                f"{wanted} is not present in the mounted Ollama shelf; "
                f"available: {', '.join(models) if models else '(none)'}"
            )

    def unload(self, model: Optional[str] = None, keep_alive: int = 0) -> None:
        try:
            requests.post(
                f"{self._validated_base_url()}/api/generate",
                json={"model": model or self.model, "prompt": "", "keep_alive": keep_alive},
                timeout=30,
                allow_redirects=False,
            ).raise_for_status()
        except requests.RequestException:
            # Unload is best-effort cleanup; runtime shutdown must continue.
            pass
        cleanup_cuda()

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        self.process = None
        cleanup_cuda()


def ollama_environment(server: OllamaServer) -> Dict[str, str]:
    """Environment consumed by the application's LLM client."""
    env = server.environment()
    env.update(
        {
            "LLM_PROVIDER": "ollama",
            "LLM_BASE_URL": server.base_url,
            "LLM_MODEL": server.model,
            "LLM_TEMPERATURE": "1.0",
            "LLM_TOP_P": "0.95",
            "LLM_TOP_K": "64",
            "LLM_NUM_CTX": "16384",
            "LLM_TIMEOUT": os.getenv("LLM_TIMEOUT", "600"),
            "LLM_THINK": "0",
        }
    )
    return env
