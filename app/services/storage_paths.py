"""Central authorization for caller-supplied filesystem paths.

Web requests and CLI arguments name files; those names must never reach
``open()``, ``shutil`` or an image/PDF library until they are proven to sit
inside a directory TaleForge owns. Every route and service uses this module so
the rules live in one place instead of drifting per caller.

The checks are deliberately paranoid because the inputs are hostile:

* NUL bytes, backslashes, Windows drive letters, UNC prefixes and ``~`` are
  rejected on every platform — a Linux container must not accept a path that
  would escape if the product were later deployed on Windows.
* The candidate is resolved with ``os.path.realpath`` so symlinks anywhere in
  the chain are followed *before* the containment test. A symlink that points
  outside a trusted root is therefore rejected, not silently followed.
* Containment is tested against the resolved trusted roots, so ``..``
  components cannot walk out and back in through a different name.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, Mapping, Optional, Sequence, Union

__all__ = [
    "AllowedRoots",
    "PathNotAllowed",
    "STORAGE_ROOT_KEYS",
    "authorize_directory",
    "authorize_existing",
    "authorize_output",
    "normalize_allowed_roots",
    "safe_child",
    "storage_roots",
]

# Directory settings from app.config that may contain user-referenced files.
STORAGE_ROOT_KEYS: tuple[str, ...] = (
    "OUTPUT_DIR",
    "STUDIO_DIR",
    "STUDIO_JOB_DIR",
    "STUDIO_BACKUP_DIR",
    "PRIVATE_DATA_DIR",
    "LORA_DIR",
    "REFERENCE_DIR",
    "DATASET_DIR",
    "GENERATED_DIR",
)

_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


class PathNotAllowed(ValueError):
    """A caller-supplied path is unsafe or outside the trusted storage roots."""

    def __init__(self, code: str = "path_not_allowed") -> None:
        super().__init__(code)
        self.code = code


AllowedRoots = Union[str, os.PathLike, Iterable[Union[str, os.PathLike]]]


def normalize_allowed_roots(roots: AllowedRoots) -> tuple[Path, ...]:
    """Turn one root or a collection of roots into resolved, non-empty paths."""
    if isinstance(roots, (str, os.PathLike)):
        candidates: Iterable[Union[str, os.PathLike]] = (roots,)
    else:
        candidates = roots
    resolved = tuple(Path(os.path.realpath(os.fspath(item))) for item in candidates if os.fspath(item))
    if not resolved:
        raise PathNotAllowed("no_trusted_root")
    return resolved


def _canonical_root(value: object) -> Optional[Path]:
    if not isinstance(value, str) or not value.strip():
        return None
    return Path(os.path.realpath(os.path.expanduser(value)))


def storage_roots(config: Mapping[str, object]) -> tuple[Path, ...]:
    """Return the configured storage directories, resolved and de-duplicated."""
    roots: list[Path] = []
    for key in STORAGE_ROOT_KEYS:
        root = _canonical_root(config.get(key))
        if root is not None and root not in roots:
            roots.append(root)
    return tuple(roots)


def _resolve_user_path(value: object) -> Path:
    if not isinstance(value, str):
        raise PathNotAllowed()
    text = value.strip()
    if (
        not text
        or "\x00" in text
        or "\\" in text
        or text.startswith(("~", "//"))
        or _WINDOWS_DRIVE.match(text)
    ):
        raise PathNotAllowed()
    try:
        return Path(os.path.realpath(text))
    except (OSError, ValueError, RuntimeError) as exc:
        raise PathNotAllowed() from exc


def _check_suffix(candidate: Path, suffixes: Optional[Iterable[str]]) -> None:
    if suffixes is None:
        return
    allowed = {suffix.lower() for suffix in suffixes}
    if candidate.suffix.lower() not in allowed:
        raise PathNotAllowed()


def _check_containment(candidate: Path, roots: Sequence[Path]) -> Path:
    for root in roots:
        if candidate.is_relative_to(root):
            return candidate
    raise PathNotAllowed()


def _walk_trusted_tree(candidate: Path, root: Path) -> Path:
    """Re-derive an existing path from directory listings instead of the request.

    Every component must be present in the real tree, and the value handed back
    to callers is the directory entry itself, so no request string survives into
    the path that later code opens.
    """
    current = root
    try:
        relative = candidate.relative_to(root)
    except ValueError as exc:
        raise PathNotAllowed() from exc
    for part in relative.parts:
        try:
            match = next((entry for entry in current.iterdir() if entry.name == part), None)
        except OSError as exc:
            raise PathNotAllowed() from exc
        if match is None:
            raise PathNotAllowed()
        current = match
    return current


def authorize_existing(
    value: object,
    roots: Sequence[Path],
    *,
    suffixes: Optional[Iterable[str]] = None,
) -> Path:
    """Return the resolved path of an existing file inside a trusted root."""
    candidate = _resolve_user_path(value)
    _check_suffix(candidate, suffixes)
    root = _check_containment(candidate, roots)
    listed = _walk_trusted_tree(candidate, root)
    if not listed.is_file():
        raise PathNotAllowed()
    return listed


def authorize_output(
    value: object,
    roots: Sequence[Path],
    *,
    suffixes: Optional[Iterable[str]] = None,
) -> Path:
    """Return a resolved destination inside a trusted root (may not exist yet)."""
    candidate = _resolve_user_path(value)
    _check_suffix(candidate, suffixes)
    _check_containment(candidate, roots)
    if candidate.exists() and not candidate.is_file():
        raise PathNotAllowed()
    return candidate


def authorize_directory(value: object, roots: Sequence[Path]) -> Path:
    """Return a resolved existing directory inside a trusted root."""
    candidate = _resolve_user_path(value)
    root = _check_containment(candidate, roots)
    listed = _walk_trusted_tree(candidate, root)
    if not listed.is_dir():
        raise PathNotAllowed()
    return listed


def safe_child(base: Path, name: object) -> Path:
    """Join a single path component onto ``base``, refusing separators and ``..``."""
    if not isinstance(name, str):
        raise PathNotAllowed()
    text = name.strip()
    if (
        not text
        or "\x00" in text
        or "\\" in text
        or "/" in text
        or text in {".", ".."}
        or text.startswith("~")
        or _WINDOWS_DRIVE.match(text)
    ):
        raise PathNotAllowed()
    child = Path(base) / text
    resolved_base = Path(os.path.realpath(base))
    if not Path(os.path.realpath(child)).is_relative_to(resolved_base):
        raise PathNotAllowed()
    return child
