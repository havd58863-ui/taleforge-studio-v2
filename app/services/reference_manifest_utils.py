"""Stable content fingerprints for human-reviewed character reference assets."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, Tuple


def reference_asset_paths(manifest: Dict[str, Any]) -> Iterable[Tuple[str, Path]]:
    """Yield every passing character view and the reference sheet in stable order."""
    for character_index, character in enumerate(manifest.get("characters") or []):
        slug = str(character.get("slug") or character.get("name") or character_index)
        images = character.get("images") or {}
        for view in ("close", "medium", "full"):
            for image_index, entry in enumerate(images.get(view) or []):
                if not entry.get("passed"):
                    continue
                yield (
                    f"character:{slug}:{view}:{image_index}",
                    Path(str(entry.get("path") or "")),
                )
    sheet = manifest.get("sheet") or {}
    yield ("reference-sheet", Path(str(sheet.get("path") or "")))


def reference_asset_fingerprint(manifest: Dict[str, Any]) -> str:
    """Hash asset labels and file bytes so approval expires on any asset change."""
    digest = hashlib.sha256()
    identity_context = {
        "book": manifest.get("book"),
        "characters": [
            {
                "name": character.get("name"),
                "slug": character.get("slug"),
                "consistency_token": character.get("consistency_token"),
                "visual_summary": character.get("visual_summary"),
            }
            for character in manifest.get("characters") or []
        ],
    }
    digest.update(
        json.dumps(identity_context, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )
    digest.update(b"\\0")
    count = 0
    for label, path in reference_asset_paths(manifest):
        if not path.is_file():
            raise ValueError(f"reviewed reference asset is missing: {label} ({path})")
        digest.update(label.encode("utf-8"))
        digest.update(b"\\0")
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\\0")
        count += 1
    if count < 2:
        raise ValueError("reference manifest contains no complete reviewable asset set")
    return digest.hexdigest()
