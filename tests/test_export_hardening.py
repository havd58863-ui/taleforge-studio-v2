"""Export and print bundles must not follow links or overwrite foreign files."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.services.export_service import ExportService
from app.services.print_bundle_service import PrintBundleService
from app.services.storage_paths import PathNotAllowed


@pytest.fixture()
def roots(tmp_path):
    out = tmp_path / "output"
    out.mkdir()
    return (out.resolve(),)


@pytest.fixture()
def bundle(roots):
    directory = roots[0] / "bundle"
    directory.mkdir()
    (directory / "interior.pdf").write_bytes(b"%PDF-1.4 interior")
    return directory


def test_zip_bundle_archives_the_bundle(roots, bundle):
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    produced = Path(service.zip_bundle(str(bundle), allowed_roots=roots))

    with zipfile.ZipFile(produced) as archive:
        assert archive.namelist() == ["interior.pdf"]


def test_zip_bundle_refuses_a_symlinked_file(roots, bundle, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    (bundle / "leak.pdf").symlink_to(secret)
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    with pytest.raises(PathNotAllowed):
        service.zip_bundle(str(bundle), allowed_roots=roots)

    assert not (bundle.with_suffix(".zip")).exists()


def test_zip_bundle_refuses_a_symlinked_directory(roots, bundle, tmp_path):
    (bundle / "elsewhere").symlink_to(tmp_path)
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    with pytest.raises(PathNotAllowed):
        service.zip_bundle(str(bundle), allowed_roots=roots)


def test_zip_bundle_replaces_its_own_archive_atomically(roots, bundle):
    target = bundle.with_suffix(".zip")
    target.write_bytes(b"previous")
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    produced = Path(service.zip_bundle(str(bundle), allowed_roots=roots))

    assert produced == target
    with zipfile.ZipFile(produced) as archive:
        assert archive.namelist() == ["interior.pdf"]
    assert [entry.name for entry in roots[0].iterdir() if entry.name.startswith(".")] == []


def test_zip_bundle_refuses_a_symlinked_archive_target(roots, bundle, tmp_path):
    victim = tmp_path / "victim.zip"
    victim.write_bytes(b"victim")
    (bundle.with_suffix(".zip")).symlink_to(victim)
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    with pytest.raises(PathNotAllowed):
        service.zip_bundle(str(bundle), allowed_roots=roots)

    assert victim.read_bytes() == b"victim"


def test_zip_bundle_rejects_a_target_outside_the_roots(roots, bundle, tmp_path):
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    with pytest.raises(PathNotAllowed):
        service.zip_bundle(str(bundle), str(tmp_path / "outside.zip"), allowed_roots=roots)


def test_create_bundle_rejects_traversal(roots, tmp_path):
    source = roots[0] / "art.pdf"
    source.write_bytes(b"%PDF-1.4")
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    with pytest.raises(PathNotAllowed):
        service.create_bundle("book", [str(source)], str(tmp_path / "escape"), allowed_roots=roots)


def test_create_bundle_refuses_a_symlinked_export_directory(roots, tmp_path):
    source = roots[0] / "art.pdf"
    source.write_bytes(b"%PDF-1.4")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = roots[0] / "linked"
    link.symlink_to(outside)
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    with pytest.raises(PathNotAllowed):
        service.create_bundle("book", [str(source)], str(link), allowed_roots=roots)

    assert list(outside.iterdir()) == []


def test_two_products_do_not_share_an_export_directory(roots):
    first = roots[0] / "first.pdf"
    second = roots[0] / "second.pdf"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    service = ExportService(root_dir=roots[0], allowed_roots=roots)

    one = Path(service.create_bundle("Luna", [str(first)], allowed_roots=roots))
    two = Path(service.create_bundle("Noor", [str(second)], allowed_roots=roots))

    assert one != two
    assert sorted(path.name for path in one.iterdir()) == ["first.pdf", "manifest.json"]
    assert sorted(path.name for path in two.iterdir()) == ["manifest.json", "second.pdf"]


def test_print_bundle_refuses_a_symlinked_output_directory(roots, tmp_path):
    interior = roots[0] / "interior.pdf"
    interior.write_bytes(b"%PDF-1.4")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = roots[0] / "print-link"
    link.symlink_to(outside)

    with pytest.raises(PathNotAllowed):
        PrintBundleService.create_print_bundle(
            "book", [str(interior)], str(link), allowed_roots=roots
        )

    assert list(outside.iterdir()) == []


def test_print_bundle_writes_a_manifest_next_to_the_files(roots):
    interior = roots[0] / "interior.pdf"
    interior.write_bytes(b"%PDF-1.4")

    manifest = PrintBundleService.create_print_bundle(
        "book", [str(interior)], str(roots[0] / "print"), allowed_roots=roots
    )

    target = Path(manifest["output_dir"])
    assert (target / "print_manifest.json").is_file()
    assert manifest["status"] == "print_ready"
