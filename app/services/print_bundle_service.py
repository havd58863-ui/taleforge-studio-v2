"""Print bundle assembly (interior + cover + guides + manifest).

The bundle directory is created inside an authorized parent and every file is
copied through a reservation, so a caller cannot point the bundle at a symlink
or overwrite a file this service did not create.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List

from app.services.export_service import _ensure_directory
from app.services.storage_paths import authorize_existing, copy_output, write_output


class PrintBundleService:
    REQUIRED = ("interior", "cover")

    @staticmethod
    def create_print_bundle(
        product_name: str,
        source_files: List[str],
        output_dir: str,
        specs: Dict[str, Any] | None = None,
        *,
        allowed_roots: Iterable[str | Path],
    ) -> Dict[str, Any]:
        roots = tuple(Path(root).resolve() for root in allowed_roots)
        target = _ensure_directory(output_dir, roots)

        copied: List[str] = []
        for file_path in source_files or []:
            src = authorize_existing(file_path, roots)
            destination = target / src.name
            copy_output(str(destination), roots, src)
            copied.append(str(destination))

        manifest = {
            "product_name": product_name,
            "specs": specs or {
                "trim": "6x9 in",
                "bleed": "0.125 in (3 mm)",
                "safe_margin": "0.5 in (12 mm)",
                "color": "sRGB → printer profile at proofing",
                "resolution": "300 dpi",
            },
            "files": [Path(p).name for p in copied],
            "missing": [],
            "status": "print_ready" if copied else "incomplete",
        }
        write_output(
            str(target / "print_manifest.json"),
            roots,
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        manifest["output_dir"] = str(target)
        return manifest
