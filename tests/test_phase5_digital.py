"""Phase 5 gate: EPUB 3 Fixed-Layout and RGB screen PDF."""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pymupdf
import pytest
from PIL import Image, ImageDraw

from app.services.book_structure_service import BookStructureService
from app.services.ebook_service import EbookService, EbookValidationError
from app.services.render_service import RenderService
import app.services.render_service as render_service_module
import app.services.vector_service as vector_service_module
from app.services.vector_service import VectorService
from app.services.story_ingest_service import StoryIngestError, StoryIngestService
from app.services.hf_revision import resolve_hf_revision


def _build_book(tmp_path: Path) -> Tuple[object, List[Dict], List[Optional[str]], str]:
    story = [
        f"Page {index} follows Luna through the lantern forest with a brave heart."
        for index in range(1, 25)
    ]
    beats = (
        ["hollow", "hollow"]
        + ["inciting"] * 3
        + ["refusal"] * 3
        + ["first_attempt"] * 3
        + ["dark_moment"] * 3
        + ["turn"] * 2
        + ["climax"] * 3
        + ["resolution"] * 2
        + ["image_of_hope"] * 3
    )
    structure = BookStructureService().build(
        "Luna and the Lantern Forest",
        story,
        "en",
        subtitle="A brave little light",
        beats=beats,
        scenes=story,
    )
    art_dir = tmp_path / "art"
    art_dir.mkdir()
    wide = art_dir / "wide.jpg"
    wide_image = Image.new("RGB", (1200, 900), "#88AACC")
    draw = ImageDraw.Draw(wide_image)
    draw.rectangle((0, 0, 599, 900), fill="#B04A3A")
    draw.rectangle((600, 0, 1200, 900), fill="#3A6BB0")
    wide_image.save(wide)
    cover = art_dir / "cover.jpg"
    Image.new("RGB", (600, 900), "#CC8844").save(cover)
    images: List[Optional[str]] = []
    for page in structure.pages:
        if page.kind != "story":
            images.append(None)
            continue
        if page.spread:
            images.append(str(wide))
            continue
        image = art_dir / f"page_{page.page:03d}.jpg"
        Image.new("RGB", (600, 900), (80 + page.page * 4, 120, 160)).save(image)
        images.append(str(image))
    return structure, [page.to_dict() for page in structure.pages], images, str(cover)


def _xhtml_viewports(archive: zipfile.ZipFile) -> List[str]:
    values = []
    for name in archive.namelist():
        if not name.endswith(".xhtml"):
            continue
        text = archive.read(name).decode("utf-8")
        match = re.search(r'<meta name="viewport" content="([^"]+)"', text)
        assert match, name
        values.append(match.group(1))
    return values


def test_epub3_fixed_layout_structure(tmp_path):
    structure, pages, images, cover = _build_book(tmp_path)
    epub = Path(EbookService.create_epub(
        "Luna and the Lantern Forest",
        output_path=str(tmp_path / "luna.epub"),
        pages=pages,
        page_images=images,
        cover_image=cover,
        strict=False,
    ))
    report = EbookService.last_validation_report
    assert report["passed"], report["errors"]
    assert report["viewport"] == "width=1200, height=1800"
    assert len(report["spine"]) == structure.page_count + 1
    check = report["epubcheck"]
    if check.get("available"):
        assert check["returncode"] == 0, check

    strict_check = EbookService.validate_epub_fxl(
        str(epub), require_images=True, require_fonts=True, require_cover=True,
        require_epubcheck=True,
    )
    if not strict_check["epubcheck"].get("available"):
        assert strict_check["passed"] is False
    else:
        assert strict_check["epubcheck"]["returncode"] == 0

    with zipfile.ZipFile(epub) as archive:
        names = archive.namelist()
        assert names[0] == "mimetype"
        assert archive.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert archive.read("mimetype") == b"application/epub+zip"
        assert "OEBPS/content.opf" in names
        assert "META-INF/container.xml" in names
        assert "OEBPS/fonts/Andika-Regular.ttf" in names

        opf = archive.read("OEBPS/content.opf").decode("utf-8")
        assert '<meta property="rendition:layout">pre-paginated</meta>' in opf
        assert '<meta property="rendition:orientation">auto</meta>' in opf
        assert '<meta property="rendition:spread">landscape</meta>' in opf
        assert 'properties="cover-image"' in opf
        assert '<meta property="schema:accessibilityFeature">alternativeText</meta>' in opf
        assert 'properties="page-spread-left"' in opf
        assert 'properties="page-spread-right"' in opf
        assert 'properties="rendition:page-spread-center"' in opf
        assert "page-spread-left page-spread-right" not in opf
        assert "page-spread-right page-spread-left" not in opf

        spine = opf[opf.index("<spine"):opf.index("</spine>")]
        assert 'idref="cover-page" properties="rendition:page-spread-center"' in spine
        spread_pages = [page["page"] for page in pages if page.get("spread")]
        assert spread_pages
        for page_number in spread_pages:
            assert f'idref="page-{page_number:03d}"' in spine

        viewports = _xhtml_viewports(archive)
        assert len(set(viewports)) == 1
        assert viewports[0] == "width=1200, height=1800"

        image_count = 0
        for name in names:
            if not name.endswith(".xhtml"):
                continue
            text = archive.read(name).decode("utf-8")
            assert re.search(r'<html[^>]+lang="en"', text), name
            for tag in re.findall(r"<img\b[^>]*>", text):
                image_count += 1
                alt = re.search(r'\balt="([^"]*)"', tag)
                assert alt and alt.group(1).strip(), (name, tag)
        assert image_count >= 24

        nav = archive.read("OEBPS/nav.xhtml").decode("utf-8")
        assert 'epub:type="toc"' in nav
        assert 'epub:type="landmarks"' in nav
        assert 'epub:type="bodymatter"' in nav
        assert "page-005.xhtml" in nav

        spread = next(page for page in pages if page.get("spread") == "left")
        left = archive.read(f"OEBPS/images/page-{spread['page']:03d}.jpg")
        right = archive.read(f"OEBPS/images/page-{spread['page'] + 1:03d}.jpg")
        assert left != right


def test_epub3_validator_rejects_missing_alt(tmp_path):
    _structure, pages, images, cover = _build_book(tmp_path)
    valid = Path(EbookService.create_epub(
        "Luna and the Lantern Forest",
        output_path=str(tmp_path / "valid.epub"),
        pages=pages,
        page_images=images,
        cover_image=cover,
        strict=False,
    ))
    bad = tmp_path / "bad.epub"
    with zipfile.ZipFile(valid) as source, zipfile.ZipFile(bad, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "OEBPS/pages/page-005.xhtml":
                data = re.sub(rb'\s+alt="[^"]*"', b"", data)
            target.writestr(item, data)
    report = EbookService.validate_epub_fxl(str(bad), run_epubcheck=False)
    assert not report["passed"]
    assert any("alt text" in error for error in report["errors"])


def test_strict_production_refuses_missing_cover_and_images(tmp_path, monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    with pytest.raises(EbookValidationError, match="cover image"):
        EbookService.create_epub("Strict book", ["One page"], str(tmp_path / "strict.epub"))

    cover = tmp_path / "cover.jpg"
    Image.new("RGB", (600, 900), "#CC8844").save(cover)
    with pytest.raises(EbookValidationError, match="interior illustration"):
        EbookService.create_epub(
            "Strict book", ["One page"], str(tmp_path / "strict2.epub"), cover_image=str(cover)
        )


def test_epub3_rtl_spine_and_language(tmp_path):
    epub = Path(EbookService.create_epub(
        "كتاب القمر",
        ["مرحبا بكم في الغابة", "الصفحة الثانية"],
        output_path=str(tmp_path / "rtl.epub"),
        language="ar",
        reading_direction="rtl",
        strict=False,
    ))
    assert EbookService.last_validation_report["passed"]
    with zipfile.ZipFile(epub) as archive:
        opf = archive.read("OEBPS/content.opf").decode("utf-8")
        assert '<spine page-progression-direction="rtl">' in opf
        page = archive.read("OEBPS/pages/page-001.xhtml").decode("utf-8")
        assert 'lang="ar"' in page
        assert 'dir="rtl"' in page


def test_screen_pdf_is_rgb_trim_and_fully_embedded(tmp_path):
    _structure, pages, images, cover = _build_book(tmp_path)
    renderer = RenderService(str(tmp_path / "out"))
    screen = Path(renderer.render_screen_pdf(
        pages,
        output_name="luna_digital.pdf",
        title="Luna and the Lantern Forest",
        author="TaleForge Studio",
        page_images=images,
        cover_image=cover,
    ))
    assert screen.exists()
    raw = screen.read_bytes()
    assert b"/DeviceCMYK" not in raw
    assert b"/BleedBox" not in raw

    document = pymupdf.open(screen)
    try:
        assert document.page_count == len(pages) + 1
        first = document[0]
        assert abs(first.rect.width - 152.4 / 25.4 * 72) < 0.2
        assert abs(first.rect.height - 228.6 / 25.4 * 72) < 0.2
        assert first.rect == first.mediabox
        assert document.metadata["title"] == "Luna and the Lantern Forest"
        assert document.metadata["author"] == "TaleForge Studio"
        assert document.metadata["subject"].startswith("Digital screen edition")
        assert "picture book" in document.metadata["keywords"]
        toc = document.get_toc()
        assert len(toc) == len(pages) + 1
        assert toc[0][1] == "Cover"
        for page in document:
            fonts = page.get_fonts()
            assert fonts
            for _xref, ext, _kind, _base, _name, _encoding in fonts:
                assert ext in {"ttf", "otf"}, fonts
    finally:
        document.close()


@pytest.mark.parametrize("target_kind", ["container", "package", "nav", "page"])
def test_epub_validator_rejects_doctype_declarations(tmp_path, target_kind):
    _structure, pages, images, cover = _build_book(tmp_path)
    valid = Path(EbookService.create_epub(
        "Luna and the Lantern Forest",
        output_path=str(tmp_path / f"valid-doctype-{target_kind}.epub"),
        pages=pages,
        page_images=images,
        cover_image=cover,
        strict=False,
    ))
    hostile = tmp_path / f"hostile-doctype-{target_kind}.epub"
    with zipfile.ZipFile(valid) as source:
        names = source.namelist()
        targets = {
            "container": "META-INF/container.xml",
            "package": "OEBPS/content.opf",
            "nav": "OEBPS/nav.xhtml",
            "page": next(
                name for name in names
                if name.endswith(".xhtml") and name != "OEBPS/nav.xhtml"
            ),
        }
        member = targets[target_kind]
        hostile_xml = (
            b'<?xml version="1.0"?>'
            b'<!DOCTYPE root [<!ENTITY injected "forbidden">]>'
            b'<root>&injected;</root>'
        )
        with zipfile.ZipFile(hostile, "w") as target:
            for item in source.infolist():
                data = hostile_xml if item.filename == member else source.read(item.filename)
                target.writestr(item, data)

    report = EbookService.validate_epub_fxl(str(hostile), run_epubcheck=False)
    assert report["passed"] is False
    assert any("unsafe XML rejected" in error for error in report["errors"])


def test_screen_pdf_cache_hash_is_not_used_for_security(monkeypatch, tmp_path):
    source = tmp_path / "screen-source.png"
    Image.new("RGB", (32, 24), "#6688AA").save(source)
    original = render_service_module.hashlib.sha1
    observed = {}

    def tracked_sha1(data=b"", *, usedforsecurity=True):
        observed["usedforsecurity"] = usedforsecurity
        return original(data, usedforsecurity=usedforsecurity)

    monkeypatch.setattr(render_service_module.hashlib, "sha1", tracked_sha1)
    cache = tmp_path / "cache"
    cache.mkdir()
    output = RenderService._compressed_screen_image(str(source), cache, 64, 64)
    assert Path(output).exists()
    assert observed["usedforsecurity"] is False


def test_numpy_vector_hash_is_not_used_for_security(monkeypatch, tmp_path):
    monkeypatch.setenv("VECTOR_DB_PATH", str(tmp_path / "vectors" / "index.faiss"))
    monkeypatch.setenv("VECTOR_METADATA_PATH", str(tmp_path / "vectors" / "metadata.json"))
    original = vector_service_module.hashlib.md5
    observed = []

    def tracked_md5(data=b"", *, usedforsecurity=True):
        observed.append(usedforsecurity)
        return original(data, usedforsecurity=usedforsecurity)

    monkeypatch.setattr(vector_service_module.hashlib, "md5", tracked_md5)
    vector = VectorService()._hash_embed(["TaleForge storybook"])
    assert vector.shape == (1, 384)
    assert observed and all(value is False for value in observed)


def test_docx_ingest_rejects_doctype_declarations():
    payload = io.BytesIO()
    hostile_document = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE document [<!ENTITY injected "unexpected text">]>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'<w:body><w:p><w:r><w:t>&injected;</w:t></w:r></w:p></w:body></w:document>'
    )
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("word/document.xml", hostile_document)

    with pytest.raises(StoryIngestError, match="unsafe XML"):
        StoryIngestService._docx_text(payload.getvalue())



def test_huggingface_revision_requires_immutable_commit_in_strict_mode(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.delenv("TALEFORGE_TEST_REVISION", raising=False)
    with pytest.raises(RuntimeError, match="40-character commit SHA"):
        resolve_hf_revision("TALEFORGE_TEST_REVISION")

    monkeypatch.setenv("TALEFORGE_TEST_REVISION", "main")
    with pytest.raises(RuntimeError, match="40-character commit SHA"):
        resolve_hf_revision("TALEFORGE_TEST_REVISION")

    commit = "a" * 40
    monkeypatch.setenv("TALEFORGE_TEST_REVISION", commit)
    assert resolve_hf_revision("TALEFORGE_TEST_REVISION") == commit


def test_huggingface_revision_uses_development_default_when_not_strict(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION", "false")
    monkeypatch.delenv("TALEFORGE_TEST_REVISION", raising=False)
    assert resolve_hf_revision("TALEFORGE_TEST_REVISION") == "main"


def test_huggingface_revision_resolves_latest_commit_once_in_strict_mode(monkeypatch):
    commit = "b" * 40

    class _RepoInfo:
        sha = commit

    class _Api:
        def __init__(self):
            self.kwargs = None

        def repo_info(self, **kwargs):
            self.kwargs = kwargs
            return _RepoInfo()

    api = _Api()
    monkeypatch.setenv("STRICT_PRODUCTION", "true")
    monkeypatch.delenv("TALEFORGE_TEST_REVISION", raising=False)
    resolved = resolve_hf_revision(
        "TALEFORGE_TEST_REVISION",
        repo_id="org/private-data",
        repo_type="dataset",
        api=api,
    )
    assert resolved == commit
    assert api.kwargs == {"repo_id": "org/private-data", "repo_type": "dataset"}
