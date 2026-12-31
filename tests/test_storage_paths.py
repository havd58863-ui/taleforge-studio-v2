"""Regression locks for the central storage-path authorization helper.

Every API route that accepts a filesystem path must resolve it through this
module. These tests describe the hostile inputs that must never reach
``open()``, ``shutil.copy`` or a PDF/image library.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image

from app.services.storage_paths import (
    PathNotAllowed,
    authorize_existing,
    authorize_output,
    normalize_allowed_roots,
    safe_child,
    storage_roots,
)


@pytest.fixture()
def roots(tmp_path):
    out = tmp_path / "output"
    private = tmp_path / "secure"
    out.mkdir()
    private.mkdir()
    return (out.resolve(), private.resolve())


def test_existing_file_inside_root_is_returned_resolved(roots):
    target = roots[0] / "art" / "page.png"
    target.parent.mkdir()
    target.write_bytes(b"png")

    resolved = authorize_existing(str(target), roots)

    assert resolved == target.resolve()
    assert resolved.is_file()


def test_relative_path_resolves_against_current_directory(roots, monkeypatch):
    target = roots[0] / "page.png"
    target.write_bytes(b"png")
    monkeypatch.chdir(roots[0])

    assert authorize_existing("page.png", roots) == target.resolve()


@pytest.mark.parametrize(
    "hostile",
    [
        "/etc/passwd",
        "/etc/shadow",
        "../outside.png",
        "../../etc/passwd",
        "sub/../../outside.png",
        "~/secret.png",
        "",
        "   ",
        "page\x00.png",
        "C:\\Windows\\win.ini",
        "c:/windows/win.ini",
        "\\\\server\\share\\file.png",
        "//server/share/file.png",
        "..\\..\\windows\\win.ini",
    ],
)
def test_hostile_shapes_are_rejected(roots, hostile):
    with pytest.raises(PathNotAllowed):
        authorize_existing(hostile, roots)


def test_symlink_escape_is_rejected(roots, tmp_path):
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"secret")
    link = roots[0] / "link.png"
    os.symlink(secret, link)

    with pytest.raises(PathNotAllowed):
        authorize_existing(str(link), roots)


def test_symlinked_directory_escape_is_rejected(roots, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "page.png").write_bytes(b"png")
    os.symlink(outside, roots[0] / "escape")

    with pytest.raises(PathNotAllowed):
        authorize_existing(str(roots[0] / "escape" / "page.png"), roots)


def test_missing_file_is_rejected(roots):
    with pytest.raises(PathNotAllowed):
        authorize_existing(str(roots[0] / "missing.png"), roots)


def test_directory_is_rejected_as_existing_file(roots):
    with pytest.raises(PathNotAllowed):
        authorize_existing(str(roots[0]), roots)


def test_suffix_allow_list_is_enforced(roots):
    target = roots[0] / "notes.txt"
    target.write_text("x", encoding="utf-8")

    assert authorize_existing(str(target), roots, suffixes={".txt"}) == target.resolve()
    with pytest.raises(PathNotAllowed):
        authorize_existing(str(target), roots, suffixes={".png", ".jpg"})


def test_output_inside_root_may_not_exist_yet(roots):
    target = roots[0] / "bundle" / "cover.png"

    resolved = authorize_output(str(target), roots)

    assert resolved == target.resolve()
    assert not resolved.exists()


@pytest.mark.parametrize(
    "hostile",
    [
        "/tmp/elsewhere/cover.png",
        "bundle/../../../escape/cover.png",
        "C:\\temp\\cover.png",
        "\\\\server\\share\\cover.png",
        "",
        "bad\x00name.png",
    ],
)
def test_output_escapes_are_rejected(roots, hostile):
    with pytest.raises(PathNotAllowed):
        authorize_output(hostile, roots)


def test_output_rejects_symlinked_parent_escape(roots, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, roots[0] / "escape")

    with pytest.raises(PathNotAllowed):
        authorize_output(str(roots[0] / "escape" / "cover.png"), roots)


def test_safe_child_rejects_traversal_components(roots):
    with pytest.raises(PathNotAllowed):
        safe_child(roots[0], "../../evil.pdf")
    with pytest.raises(PathNotAllowed):
        safe_child(roots[0], "sub/evil.pdf")
    with pytest.raises(PathNotAllowed):
        safe_child(roots[0], "C:\\evil.pdf")
    with pytest.raises(PathNotAllowed):
        safe_child(roots[0], "")


def test_safe_child_accepts_a_plain_filename(roots):
    assert safe_child(roots[0], "cover.pdf") == roots[0] / "cover.pdf"


def test_storage_roots_reads_configured_directories(tmp_path):
    config = {
        "OUTPUT_DIR": str(tmp_path / "out"),
        "STUDIO_DIR": str(tmp_path / "studio"),
        "PRIVATE_DATA_DIR": "",
        "not_a_root": str(tmp_path / "ignored"),
    }

    roots = storage_roots(config)

    assert (tmp_path / "out").resolve() in roots
    assert (tmp_path / "studio").resolve() in roots
    assert all(isinstance(root, Path) for root in roots)
    assert (tmp_path / "ignored").resolve() not in roots


def test_normalize_allowed_roots_accepts_one_root_or_many(tmp_path):
    single = normalize_allowed_roots(str(tmp_path / "out"))
    many = normalize_allowed_roots([str(tmp_path / "out"), str(tmp_path / "private")])

    assert single == ((tmp_path / "out").resolve(),)
    assert len(many) == 2
    with pytest.raises(PathNotAllowed):
        normalize_allowed_roots([])


def test_prepress_and_render_thread_trusted_roots(tmp_path):
    """The renderer must pass roots, otherwise the prepress chain breaks at runtime."""
    from app.services.page_layout_service import PageLayoutService
    from app.services.prepress_service import PrepressService
    from app.services.render_service import _image_roots

    layout = PageLayoutService.build_layout(trim_size="US_6_X_9", page_type="single")
    source = tmp_path / "outside.png"
    Image.new("RGB", (64, 64), "white").save(source)

    with pytest.raises(TypeError):
        PrepressService().prepare_image(str(source), layout, str(tmp_path / "out.png"))
    with pytest.raises(PathNotAllowed):
        PrepressService().prepare_image(
            str(source), layout, str(tmp_path / "out.png"), allowed_roots=str(tmp_path / "elsewhere")
        )

    roots = _image_roots(tmp_path / "out")
    assert (tmp_path / "out").resolve() in roots
