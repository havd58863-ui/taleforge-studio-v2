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
import shutil
import stat
import uuid
from pathlib import Path
from typing import IO, Iterable, Mapping, Optional, Sequence, Union

__all__ = [
    "AllowedRoots",
    "PathNotAllowed",
    "ReservedOutput",
    "STORAGE_ROOT_KEYS",
    "authorize_directory",
    "authorize_existing",
    "authorize_new_directory",
    "authorize_output",
    "copy_output",
    "normalize_allowed_roots",
    "reserve_output",
    "safe_child",
    "storage_roots",
    "write_output",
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


def _containing_root(candidate: Path, roots: Sequence[Path]) -> Path:
    for root in roots:
        if candidate.is_relative_to(root):
            return root
    raise PathNotAllowed()


def _check_containment(candidate: Path, roots: Sequence[Path]) -> Path:
    _containing_root(candidate, roots)
    return candidate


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


class ReservedOutput:
    """A destination file this process created exclusively.

    The writer receives a descriptor on the inode that was reserved, not the
    name the request supplied, so a later swap of the directory entry cannot
    redirect the bytes. ``path`` is re-derived from the directory listing and
    exists only so responses and manifests can name the file.
    """

    def __init__(
        self,
        path: Path,
        descriptor: int,
        final: Optional[Path] = None,
    ) -> None:
        self.path = path
        self._descriptor = descriptor
        self._final = final
        self._kept = False

    def open(self, mode: str = "wb"):
        """Return a writable handle on the reserved inode."""
        if self._descriptor < 0:
            raise PathNotAllowed("output_closed")
        return os.fdopen(os.dup(self._descriptor), mode)

    def keep(self) -> None:
        """Keep the file when the reservation leaves its context."""
        self._kept = True

    def close(self) -> None:
        if self._descriptor >= 0:
            os.close(self._descriptor)
            self._descriptor = -1

    def __enter__(self) -> "ReservedOutput":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()
        if self._kept:
            if self._final is not None:
                os.replace(self.path, self._final)
        else:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass


def _listed_entry(directory: Path, expected: os.stat_result) -> Path:
    """Return the directory entry that is the inode just created, by listing."""
    try:
        entries = list(os.scandir(directory))
    except OSError as exc:
        raise PathNotAllowed("output_unreadable") from exc
    for entry in entries:
        try:
            listed = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if (listed.st_dev, listed.st_ino) == (expected.st_dev, expected.st_ino):
            return directory / entry.name
    raise PathNotAllowed("output_changed")


def authorize_new_directory(value: object, roots: Sequence[Path]) -> Path:
    """Return an existing directory inside a trusted root, creating it once.

    The parent must already exist, so the directory is created one level at a
    time inside a tree the caller has been authorized for, and the value handed
    back is re-derived from the directory listing.
    """
    candidate = _resolve_user_path(value)
    root = _check_containment(candidate, roots)
    if candidate.exists():
        listed = _walk_trusted_tree(candidate, root)
        if not listed.is_dir() or listed.is_symlink():
            raise PathNotAllowed("not_a_directory")
        return listed
    try:
        os.mkdir(candidate)
    except FileExistsError:
        pass
    except OSError as exc:
        raise PathNotAllowed("parent_missing") from exc
    listed = _walk_trusted_tree(candidate, root)
    if not listed.is_dir() or listed.is_symlink():
        raise PathNotAllowed("not_a_directory")
    return listed


def _make_parents(root: Path, directory: Path) -> None:
    """Create missing directories between ``root`` and ``directory``, one level at a time."""
    try:
        relative = directory.relative_to(root)
    except ValueError as exc:
        raise PathNotAllowed() from exc
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise PathNotAllowed("parent_is_symlink")
        try:
            os.mkdir(current)
        except FileExistsError:
            if not current.is_dir():
                raise PathNotAllowed("parent_not_a_directory") from None
        except OSError as exc:
            raise PathNotAllowed("parent_missing") from exc
    if not Path(os.path.realpath(current)).is_relative_to(Path(os.path.realpath(root))):
        raise PathNotAllowed()


def reserve_output(
    value: object,
    roots: Sequence[Path],
    *,
    suffixes: Optional[Iterable[str]] = None,
    replace: bool = False,
    create_parents: bool = False,
) -> ReservedOutput:
    """Create a destination exclusively inside a trusted root and reserve it.

    ``O_CREAT | O_EXCL`` refuses to overwrite an existing file or follow a
    symlink at the destination, and the parent directory is opened with
    ``O_DIRECTORY | O_NOFOLLOW`` so the entry is created in the directory that
    was authorized rather than in whatever a swapped path component names.

    With ``replace=True`` the bytes go to a server-named temporary entry in the
    same directory and ``os.replace`` moves it onto the destination when the
    reservation is kept, so refreshing an artefact this service owns never
    writes through a name the caller chose.
    """
    candidate = _resolve_user_path(value)
    _check_suffix(candidate, suffixes)
    root = _containing_root(candidate, roots)
    if create_parents:
        _make_parents(root, candidate.parent)
    if replace:
        entry_name = f".{uuid.uuid4().hex}.{candidate.name}"
        final: Optional[Path] = candidate
    else:
        entry_name = candidate.name
        final = None
    # The entry name is one component, never a path: it must not carry a
    # separator and must not be a directory reference.
    entry_name = os.path.basename(entry_name)
    if entry_name in {"", ".", ".."} or os.sep in entry_name or (os.altsep and os.altsep in entry_name):
        raise PathNotAllowed("bad_name")
    try:
        parent = os.open(candidate.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise PathNotAllowed("output_parent_unavailable") from exc
    try:
        descriptor = os.open(
            entry_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent,
        )
    except FileExistsError as exc:
        raise PathNotAllowed("output_exists") from exc
    except OSError as exc:
        raise PathNotAllowed("output_unwritable") from exc
    finally:
        os.close(parent)
    try:
        created = os.fstat(descriptor)
        if not stat.S_ISREG(created.st_mode):
            raise PathNotAllowed("output_not_regular")
        path = _listed_entry(candidate.parent, created)
    except BaseException:
        os.close(descriptor)
        raise
    return ReservedOutput(path, descriptor, final)


def authorize_directory(value: object, roots: Sequence[Path]) -> Path:
    """Return a resolved existing directory inside a trusted root."""
    candidate = _resolve_user_path(value)
    root = _check_containment(candidate, roots)
    listed = _walk_trusted_tree(candidate, root)
    if not listed.is_dir():
        raise PathNotAllowed()
    return listed


def write_output(
    value: object,
    roots: Sequence[Path],
    payload: Union[bytes, IO[bytes]],
    *,
    suffixes: Optional[Iterable[str]] = None,
    replace: bool = True,
) -> Path:
    """Write ``payload`` to a reserved destination and return its listed path."""
    with reserve_output(value, roots, suffixes=suffixes, replace=replace) as reserved:
        with reserved.open("wb") as handle:
            if isinstance(payload, (bytes, bytearray, memoryview)):
                handle.write(bytes(payload))
            else:
                shutil.copyfileobj(payload, handle)
        reserved.keep()
    return reserved.path if not replace else _resolve_user_path(value)


def copy_output(
    value: object,
    roots: Sequence[Path],
    source: Path,
    *,
    suffixes: Optional[Iterable[str]] = None,
    replace: bool = True,
) -> Path:
    """Copy an authorized source file to a reserved destination."""
    with reserve_output(value, roots, suffixes=suffixes, replace=replace) as reserved:
        with reserved.open("wb") as handle, open(source, "rb") as origin:
            shutil.copyfileobj(origin, handle)
        reserved.keep()
    return reserved.path if not replace else _resolve_user_path(value)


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
