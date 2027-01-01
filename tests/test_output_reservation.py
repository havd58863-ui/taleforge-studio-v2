"""Writing a file must not reopen a caller-supplied path.

``authorize_output`` proves a destination string sits inside a trusted root and
then hands that same string back, so the writer re-opens a name the request
chose. A symlink planted between the check and the write, or an existing file
the caller may not overwrite, is therefore invisible to the check. These tests
describe the reservation contract that replaces it.
"""
from __future__ import annotations

import pytest

from app.services.storage_paths import (
    PathNotAllowed,
    reserve_output,
)


@pytest.fixture()
def roots(tmp_path):
    out = tmp_path / "output"
    private = tmp_path / "secure"
    out.mkdir()
    private.mkdir()
    return (out.resolve(), private.resolve())


def test_reservation_creates_the_file_and_reports_a_listed_path(roots):
    reserved = reserve_output(str(roots[0] / "page.bin"), roots)
    try:
        with reserved.open("wb") as handle:
            handle.write(b"payload")
    finally:
        reserved.close()

    assert reserved.path.parent == roots[0]
    assert reserved.path.read_bytes() == b"payload"


def test_reservation_refuses_to_overwrite_an_existing_file(roots):
    target = roots[0] / "taken.bin"
    target.write_bytes(b"original")

    with pytest.raises(PathNotAllowed):
        reserve_output(str(target), roots)

    assert target.read_bytes() == b"original"


def test_reservation_refuses_a_symlink_at_the_destination(roots, tmp_path):
    secret = tmp_path / "secret.bin"
    secret.write_bytes(b"secret")
    link = roots[0] / "link.bin"
    link.symlink_to(secret)

    with pytest.raises(PathNotAllowed):
        reserve_output(str(link), roots)

    assert secret.read_bytes() == b"secret"


def test_a_swap_after_the_reservation_cannot_redirect_the_write(roots, tmp_path):
    reserved = reserve_output(str(roots[0] / "page.bin"), roots)
    victim = tmp_path / "victim.bin"
    victim.write_bytes(b"untouched")

    # An attacker with write access to the directory replaces the entry.
    reserved.path.unlink()
    reserved.path.symlink_to(victim)
    try:
        with reserved.open("wb") as handle:
            handle.write(b"attacker")
    finally:
        reserved.close()

    assert victim.read_bytes() == b"untouched"


def test_reservation_rejects_traversal_and_outside_roots(roots, tmp_path):
    for hostile in ("../escape.bin", str(tmp_path / "outside.bin"), "~/x.bin", "a\\b.bin"):
        with pytest.raises(PathNotAllowed):
            reserve_output(hostile, roots)


def test_reservation_enforces_the_suffix_allow_list(roots):
    with pytest.raises(PathNotAllowed):
        reserve_output(str(roots[0] / "page.exe"), roots, suffixes={".png"})


def test_an_unused_reservation_is_removed(roots):
    with reserve_output(str(roots[0] / "unused.bin"), roots) as reserved:
        path = reserved.path
        assert path.exists()

    assert not path.exists()


def test_a_written_reservation_survives_the_context_manager(roots):
    with reserve_output(str(roots[0] / "kept.bin"), roots) as reserved:
        with reserved.open("wb") as handle:
            handle.write(b"kept")
        reserved.keep()

    assert reserved.path.read_bytes() == b"kept"
