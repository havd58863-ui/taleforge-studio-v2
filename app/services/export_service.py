"""Export bundles for print and digital channels.

Every artefact is written through a reservation: the destination is created
exclusively inside a trusted root, and an existing artefact of this service is
replaced atomically through a server-named temporary entry. A bundle that
contains a symbolic link is refused rather than archived, because the archive
would otherwise carry the bytes the link points at.
"""
from __future__ import annotations

import json
import os
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterator, Iterable, List, Optional, Sequence, Union

from app.services.storage_paths import (
    PathNotAllowed,
    authorize_directory,
    authorize_existing,
    authorize_new_directory,
    copy_output,
    reserve_output,
    write_output,
)

_SLUG_CHARS = re.compile(r"[^a-z0-9]+")
_SLUG_MAX = 64


def _ensure_directory(value: object, roots: Sequence[Path]) -> Path:
    """Authorize an export directory, creating it once inside an authorized parent."""
    return authorize_new_directory(str(value), roots)


def _walk_bundle(bundle: Path) -> Iterator[Path]:
    """Yield the regular files under a bundle, refusing any symbolic link."""
    pending = [bundle]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as exc:
            raise PathNotAllowed("bundle_unreadable") from exc
        for entry in entries:
            if entry.is_symlink():
                raise PathNotAllowed("bundle_contains_symlink")
            path = current / entry.name
            if entry.is_dir(follow_symlinks=False):
                pending.append(path)
            elif entry.is_file(follow_symlinks=False):
                yield path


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
        target = _ensure_directory(target, roots)

        copied: List[str] = []
        for path in files or []:
            src = authorize_existing(path, roots)
            destination = target / src.name
            copy_output(str(destination), roots, src)
            copied.append(str(destination))

        if metadata is not None:
            meta_path = target / "metadata.json"
            write_output(
                str(meta_path),
                roots,
                json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"),
            )
            copied.append(str(meta_path))

        manifest = {
            "product_name": product_name,
            "files": [Path(p).name for p in copied],
            "missing": [],
            "status": "ready" if copied else "incomplete",
        }
        write_output(
            str(target / "manifest.json"),
            roots,
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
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
        target = zip_path or str(bundle.with_suffix(".zip"))
        with reserve_output(str(target), roots, suffixes={".zip"}, replace=True) as reserved:
            with reserved.open("wb") as handle, zipfile.ZipFile(
                handle, "w", zipfile.ZIP_DEFLATED
            ) as archive:
                for file in sorted(_walk_bundle(bundle)):
                    archive.write(file, file.relative_to(bundle))
            reserved.keep()
        return str(Path(os.path.realpath(target)))
