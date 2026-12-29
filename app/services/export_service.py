"""Export bundles for print and digital channels."""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional


class ExportService:
    def __init__(self, root_dir: str = "./output") -> None:
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def create_bundle(
        self,
        product_name: str,
        files: List[str],
        export_dir: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        slug = re.sub(r"[^a-z0-9_-]+", "_", str(product_name).lower()).strip("_-")[:80]
        slug = slug or "product"
        root = self.root_dir.resolve()
        target = Path(export_dir).resolve() if export_dir else (root / f"{slug}_final_export").resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError("export directory must remain inside output storage") from exc
        target.mkdir(parents=True, exist_ok=True)

        copied: List[str] = []
        missing: List[str] = []
        for path in files:
            src = Path(path).resolve()
            try:
                src.relative_to(root)
            except ValueError as exc:
                raise ValueError("export source must remain inside output storage") from exc
            if src.is_file():
                dest = target / src.name
                shutil.copy2(src, dest)
                copied.append(str(dest))
            else:
                missing.append(str(src))

        if metadata is not None:
            meta_path = target / "metadata.json"
            meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            copied.append(str(meta_path))

        manifest = {
            "product_name": product_name,
            "files": [Path(p).name for p in copied],
            "missing": missing,
            "status": "ready" if copied and not missing else "incomplete",
        }
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return str(target)

    def zip_bundle(self, bundle_dir: str, zip_path: Optional[str] = None) -> str:
        bundle = Path(bundle_dir)
        target = Path(zip_path) if zip_path else bundle.with_suffix(".zip")
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(bundle.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(bundle))
        return str(target)
