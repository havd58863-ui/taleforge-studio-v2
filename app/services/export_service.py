"""Export bundles for print and digital channels."""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Union

from app.services.storage_paths import (
    authorize_directory,
    authorize_existing,
    authorize_output,
)

_SLUG_CHARS = re.compile(r"[^a-z0-9]+")
_SLUG_MAX = 64


class ExportService:
    def __init__(
        self, root_dir: Union[str, Path] = "./output", *, allowed_roots: Optional[Iterable[Union[str, Path]]] = None
    ) -> None:
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.allowed_roots = tuple(
            Path(root).resolve() for root in (allowed_roots or [self.root_dir])
        )

    @staticmethod
    def _authorize_target(target: Path, roots: Sequence[Path]) -> Path:
        """Authorize an export directory that may already exist from a previous run."""
        if target.exists():
            return authorize_directory(str(target), roots)
        return authorize_output(str(target), roots)

    @staticmethod
    def _slug(product_name: object) -> str:
        """Reduce a display name to a single safe path component."""
        text = _SLUG_CHARS.sub("_", str(product_name or "").lower()).strip("_")
        return text[:_SLUG_MAX].strip("_") or "product"

    def create_bundle(
        self,
        product_name: str,
        files: List[str],
        export_dir: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        *,
        allowed_roots: Optional[Sequence[Path]] = None,
    ) -> str:
        roots = tuple(allowed_roots) if allowed_roots else self.allowed_roots
        target = (
            Path(export_dir)
            if export_dir
            else self.root_dir / f"{self._slug(product_name)}_final_export"
        )
        target = self._authorize_target(target, roots)
        target.mkdir(parents=True, exist_ok=True)

        copied: List[str] = []
        for path in files or []:
            src = authorize_existing(path, roots)
            dest = target / src.name
            shutil.copy2(src, dest)
            copied.append(str(dest))

        if metadata is not None:
            meta_path = target / "metadata.json"
            meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            copied.append(str(meta_path))

        manifest = {
            "product_name": product_name,
            "files": [Path(p).name for p in copied],
            "missing": [],
            "status": "ready" if copied else "incomplete",
        }
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return str(target)

    def zip_bundle(
        self,
        bundle_dir: str,
        zip_path: Optional[str] = None,
        *,
        allowed_roots: Optional[Sequence[Path]] = None,
    ) -> str:
        roots = tuple(allowed_roots) if allowed_roots else self.allowed_roots
        bundle = authorize_directory(bundle_dir, roots)
        target = authorize_output(zip_path or str(bundle.with_suffix(".zip")), roots)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(bundle.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(bundle))
        return str(target)
