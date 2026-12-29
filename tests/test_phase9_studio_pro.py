"""Phase 9 — studio pro: market-first, bilingual, ingest, full-auto and resilience."""
from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from app import create_app
from app.config import TestingConfig
from app.services.bilingual_service import BilingualService
from app.services.book_structure_service import BookStructureService
from app.services.ebook_service import EbookService
from app.services.market_research_service import MarketResearchService
from app.services.metadata_service import MetadataService
from app.services.page_layout_service import KDP_BLEED_MM, KDP_MIN_GUTTER_MM, PageLayoutService
from app.services.render_service import RenderService
from app.services.story_ingest_service import StoryIngestService
from app.services.studio_service import StudioService, StudioError


@pytest.fixture()
def app(tmp_path):
    application = create_app(TestingConfig)
    application.config.update(
        TESTING=True,
        SECRET_KEY="phase9-test-secret",
        STUDIO_DIR=str(tmp_path / "studio"),
        STUDIO_JOB_DIR=str(tmp_path / "jobs"),
        STUDIO_BACKUP_DIR=str(tmp_path / "backup"),
        TALEFORGE_ACCESS_PIN="",
    )
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def project(client):
    response = client.post(
        "/api/studio/projects",
        json={
            "title": "Luna and the Lantern Forest",
            "language": "de-en",
            "age_min": 4,
            "age_max": 8,
            "reading_direction": "ltr",
            "premise": "Luna shares her light with a dark lantern.",
            "setting": "A forest of lanterns",
            "characters": "Luna | protagonist | a curious girl with a brass lantern",
        },
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()["project"]


def _story(paragraphs: int = 24) -> str:
    return "\n\n".join(
        f"Page {index}. Luna finds a small lantern in the whispering forest and shares its warm light "
        f"with a friend who has lost the way home."
        for index in range(1, paragraphs + 1)
    )


def _valid_story() -> str:
    """24 pages that satisfy the editorial gate: word budget and a refrain used three times."""
    pages = []
    for index in range(1, 25):
        text = "Luna holds the warm lamp. She walks with her friend past soft green moss."
        if index in (6, 14, 22):
            text = "Luna holds the warm lamp. One small step at a time."
        pages.append(text)
    return "\n\n".join(pages)


def test_market_research_runs_before_writing_and_saves_brief(client, project, app):
    response = client.post(f"/api/studio/projects/{project['id']}/market")
    assert response.status_code == 200, response.get_data(as_text=True)
    market = response.get_json()["market_brief"]
    assert market["before_writing"] is True
    assert market["pair"] == "de-en"
    assert market["tone"] and market["vocabulary"] and market["commercial_hook"]
    assert market["keywords"] and market["keywords_secondary"]
    assert market["keywords_combined"]
    brief_path = Path(app.config["STUDIO_DIR"]) / project["id"] / "market_brief.json"
    assert brief_path.exists()
    book = client.get(f"/api/studio/projects/{project['id']}").get_json()["project"]
    assert book["has_book"] is True


def test_bilingual_de_en_and_es_en_are_explicit_everywhere(app):
    with app.app_context():
        pairs = BilingualService.available_pairs()
        codes = {pair["code"] for pair in pairs}
        assert {"de-en", "es-en"}.issubset(codes)

        story = [f"Seite {index}: Luna teilt das Licht." for index in range(1, 25)]
        secondary = [f"Page {index}: Luna shares the light." for index in range(1, 25)]
        structure = BookStructureService().build(
            title="Luna",
            story=story,
            language="de",
            story_secondary=secondary,
            language_secondary="en",
            title_secondary="Luna",
        )
        copyright_page = next(page for page in structure.pages if page.kind == "copyright")
        assert "Alle Rechte" in copyright_page.text
        assert "All rights reserved" in copyright_page.text_secondary
        assert any(page.text_secondary for page in structure.pages if page.kind == "story")

        metadata = MetadataService.create_metadata(
            product_id="luna-de-en",
            title="Luna",
            language="de",
            language_secondary="en",
            keywords=["Kinderbuch"],
            keywords_secondary=["children's book"],
        )
        assert metadata.bilingual_pair == "de-en"
        assert "DE/EN bilingual" in metadata.listing_title
        assert metadata.metadata_json["language_secondary"] == "en"
        assert metadata.metadata_json["kdp_language"] == "de"
        assert metadata.metadata_json["bilingual_edition"] is True
        assert metadata.cover_badge == "Bilingual Edition · DE-EN"
        assert metadata.metadata_json["cover"]["badge"] == metadata.cover_badge
        assert "Bilingual Edition" in metadata.listing_description
        assert "bilingual children's book" in metadata.seo_keywords


def test_story_ingest_splits_free_text_to_24_pages_with_scenes(client, project):
    response = client.post(
        f"/api/studio/projects/{project['id']}/ingest",
        data={
            "story_text": _story(12),
            "characters": "Luna | protagonist | a girl with a brass lantern\nPip | companion | a glowing spirit",
            "title": "Luna's Lantern",
        },
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    payload = response.get_json()
    book = payload["book"]
    assert payload["pages"] == 24
    assert len(book["pages"]) == 24
    assert all(page["text"] for page in book["pages"])
    assert all(page["scene"] for page in book["pages"])
    assert book["market_brief"]["before_writing"] is True
    assert book["structure"]["story_pages"] == 24
    assert (Path(client.application.config["STUDIO_DIR"]) / project["id"] / "market_brief.json").exists()


def test_story_ingest_supports_docx_and_json():
    docx = io.BytesIO()
    with zipfile.ZipFile(docx, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
            'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Luna finds a lantern.</w:t>'
            "</w:r></w:p><w:p><w:r><w:t>Pip shares the light.</w:t></w:r></w:p></w:body></w:document>",
        )
    assert "Luna finds a lantern." in StoryIngestService.extract_text("story.docx", docx.getvalue())
    json_story = StoryIngestService.extract_text(
        "story.json", b'{"pages":[{"text":"Page one."},{"text":"Page two."}]}'
    )
    assert "Page one." in json_story and "Page two." in json_story


def test_full_auto_runs_in_order_unloads_ollama_and_reports_progress(app, project, monkeypatch):
    calls: list[str] = []

    def fake_command(command, log, cwd):
        log("stub command: " + " ".join(command[-3:]))
        return 0

    def fake_art(self, project_dir, book, log):
        log("stub art")

    def fake_unload(log):
        calls.append("unload")

    monkeypatch.setattr(StudioService, "_run_command", staticmethod(fake_command))
    monkeypatch.setattr(StudioService, "_demo_art", fake_art)
    monkeypatch.setattr(StudioService, "unload_ollama", staticmethod(fake_unload))
    progress: list[int] = []
    with app.app_context():
        result = StudioService().execute_job(
            "full_auto",
            project["id"],
            {"demo": True, "story_text": _valid_story()},
            progress=lambda percent, _message: progress.append(percent),
        )
    assert result["ok"] is True
    assert calls == ["unload"]
    assert progress[0] == 5 and progress[-1] == 100
    assert 15 in progress and 45 in progress and 58 in progress and 82 in progress



def test_manual_art_and_production_cannot_trust_client_approval_flag(app, project):
    pages = [
        {"page": index + 1, "text": f"Luna finds the lantern on page {index + 1}.",
         "scene": "Luna in the lantern forest."}
        for index in range(24)
    ]
    with app.app_context():
        service = StudioService()
        book = service.save_manuscript(
            project["id"],
            raw_text=json.dumps({"approved": True, "pages": pages}),
        )
        assert book["approved"] is False
        with pytest.raises(StudioError, match="must pass TaleForge editorial review"):
            service.execute_job("art", project["id"], params={"demo": False})
        with pytest.raises(StudioError, match="must pass TaleForge editorial review"):
            service.execute_job("produce", project["id"], params={"demo": False})

def test_dashboard_upload_controls_defaults_and_full_auto_are_visible(client, project):
    dashboard = client.get("/dashboard").get_data(as_text=True)
    assert "quick-uploads" in dashboard
    assert "data-dashboard-upload" in dashboard
    assert "data-fill-defaults" in dashboard
    assert "DE-EN" in dashboard and "ES-EN" in dashboard

    project_page = client.get(f"/studio/projects/{project['id']}").get_data(as_text=True)
    assert 'data-job-action="full_auto"' in project_page
    assert "story-ingest" in project_page
    assert "character_images" in project_page
    assert "data-ajax-form" in project_page
    assert "data-job-message" in project_page


def test_tailscale_watchdog_and_colab_bootstrap_are_wired():
    root = Path(__file__).resolve().parents[1]
    for script in ("scripts/start_tailscale_ui.sh", "scripts/tailscale_watchdog.sh", "scripts/colab_bootstrap.sh"):
        result = subprocess.run(["bash", "-n", str(root / script)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    launcher = (root / "scripts/start_tailscale_ui.sh").read_text(encoding="utf-8")
    watchdog = (root / "scripts/tailscale_watchdog.sh").read_text(encoding="utf-8")
    assert "tailscale_watchdog.sh" in launcher and "WATCHDOG" in launcher
    for script in (launcher, watchdog):
        assert "gunicorn" in script
        assert "--workers 1" in script and "--threads 8" in script
        assert "wsgi:app" in script
    bootstrap = (root / "scripts/colab_bootstrap.sh").read_text(encoding="utf-8")
    assert "--system-site-packages" in bootstrap
    assert "STUDIO_BACKUP_DIR" in bootstrap
    assert "/content/drive/MyDrive/TaleForge_Books" in bootstrap
    assert 'RUNTIME_VENV="${TALEFORGE_VENV:-/content/taleforge-venv}"' in bootstrap
    assert "mkdir -p \"$PERSIST\"/{archives" in bootstrap
    assert "start" in bootstrap
    assert "threaded=True" in (root / "run_server.py").read_text(encoding="utf-8")


def test_market_brief_direct_service_has_bilingual_keywords(tmp_path):
    service = MarketResearchService(str(tmp_path / "empty"))
    brief = service.build_brief(
        {"title": "Luna", "premise": "A child shares light", "setting": "forest"},
        language="es", language_secondary="en", age_min=4, age_max=8,
    )
    assert brief["pair"] == "es-en"
    assert brief["keywords"] and brief["keywords_secondary"]
    assert brief["target_market"] == "es"
    assert brief["confidence"] == "low"

def test_story_upload_with_character_images_builds_reference_and_full_auto_reuses_it(
    client, project, app, monkeypatch
):
    images = []
    for name, color in (("luna.png", (220, 80, 40)), ("pip.png", (40, 180, 120))):
        buffer = io.BytesIO()
        Image.new("RGB", (320, 420), color).save(buffer, format="PNG")
        buffer.seek(0)
        images.append((buffer, name))
    response = client.post(
        f"/api/studio/projects/{project['id']}/ingest",
        data={
            "file": (io.BytesIO(_valid_story().encode("utf-8")), "story.txt"),
            "character_names": "Luna, Pip",
            "character_images": images,
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    book = response.get_json()["book"]
    project_dir = Path(app.config["STUDIO_DIR"]) / project["id"]
    reference = Path(book["reference_sheet"])
    assert reference.exists() and reference.name == "reference_sheet.png"
    assert len(book["character_images"]) == 2
    assert {item["character"] for item in book["character_images"]} == {"Luna", "Pip"}
    assert (project_dir / "uploads" / "characters" / "manifest.json").exists()
    assert len(list((project_dir / "training" / "characters").glob("*"))) == 2
    luna = next(character for character in book["characters"] if character["name"] == "Luna")
    assert luna["reference_image"] and luna["reference_images"]

    commands: list[list[str]] = []

    def fake_command(command, log, cwd):
        commands.append(list(command))
        log("stub command")
        return 0

    monkeypatch.setattr(StudioService, "_run_command", staticmethod(fake_command))
    monkeypatch.setattr(StudioService, "_demo_art", staticmethod(lambda *args: None))
    monkeypatch.setattr(StudioService, "unload_ollama", staticmethod(lambda *args: None))
    with app.app_context():
        result = StudioService().execute_job("full_auto", project["id"], {"demo": True})
    assert result["ok"] is True
    art_commands = [command for command in commands if "generate_scenes.py" in " ".join(command)]
    assert art_commands
    assert any("--reference-sheet" in command for command in art_commands)
    assert any(str(reference) in command for command in art_commands)


def test_kdp_gutter_is_at_least_9_6_mm_and_heel_has_no_bleed():
    assert KDP_MIN_GUTTER_MM >= 9.6
    for side in ("left", "right"):
        layout = PageLayoutService.build_interior_layout(
            side=side, page_type="full_bleed", bleed_mm=KDP_BLEED_MM
        )
        assert layout.gutter_mm >= 9.6
        assert layout.is_valid, layout.warnings
        if side == "right":
            assert layout.image_block.x_mm == pytest.approx(0.0)
            assert layout.trim_x_mm == pytest.approx(0.0)
        else:
            assert layout.image_block.x_mm == pytest.approx(-KDP_BLEED_MM)
            assert layout.image_block.x_mm + layout.image_block.width_mm == pytest.approx(
                layout.page_width_mm
            )
    legacy = PageLayoutService.build_interior_layout(gutter_mm=6.35)
    assert any("KDP 9.6 mm" in warning for warning in legacy.warnings)


def test_epub_and_screen_pdf_stay_under_send_to_kindle_limit(tmp_path):
    story = [f"Page {index}. Luna shares a small lantern with a friend." for index in range(1, 25)]
    structure = BookStructureService().build(title="Luna", story=story, language="en")
    pages = [page.to_dict() for page in structure.pages]
    art = []
    for index in range(1, 25):
        path = tmp_path / f"page_{index:03d}.png"
        image = Image.new("RGB", (1200, 1800), ((index * 17) % 255, 90, 140))
        image.save(path, format="PNG")
        art.append(path)
    cover = tmp_path / "cover.png"
    Image.new("RGB", (1200, 1800), (30, 90, 160)).save(cover, format="PNG")
    page_images = [None] * 4 + [str(path) for path in art] + [None] * 4
    epub = EbookService.create_epub(
        "Luna",
        output_path=str(tmp_path / "luna.epub"),
        cover_image=str(cover),
        pages=pages,
        page_images=page_images,
        strict=False,
    )
    assert Path(epub).stat().st_size <= 15_500_000
    assert EbookService.last_validation_report["within_send_to_kindle_limit"] is True
    renderer = RenderService(str(tmp_path / "pdf"))
    screen = renderer.render_screen_pdf(
        pages,
        output_name="luna_screen.pdf",
        title="Luna",
        page_images=page_images,
        cover_image=str(cover),
    )
    assert Path(screen).stat().st_size <= 15_500_000
    assert renderer.last_screen_report["within_send_to_kindle_limit"] is True


def test_prefect_stage_runner_preserves_order_without_prefect(monkeypatch):
    from app.services.prefect_orchestration_service import PrefectOrchestrationService

    monkeypatch.setenv("TALEFORGE_ORCHESTRATION", "sequential")
    calls = []
    result = PrefectOrchestrationService.run(
        flow_name="test-flow",
        stages=[
            ("first", lambda: calls.append("first") or 1),
            ("second", lambda: calls.append("second") or 2),
        ],
    )
    assert calls == ["first", "second"]
    assert result == {"first": 1, "second": 2}


def test_project_slug_is_safe_for_arbitrary_user_titles():
    from hypothesis import given, strategies as st
    from app.services.studio_service import _slug
    import re

    @given(st.text())
    def property_check(title):
        slug = _slug(title)
        assert 1 <= len(slug) <= 60
        assert re.fullmatch(r"[a-z0-9-]+", slug)

    property_check()



def test_market_dataset_is_not_misrepresented_as_high_confidence_live_demand(tmp_path):
    dataset_dir = tmp_path / "market"
    dataset_dir.mkdir()
    (dataset_dir / "books.csv").write_text(
        "title,description,category,rating\n"
        "A Lantern for Luna,A child finds courage in a forest,Juvenile Fiction,4.8\n"
        "The Sleepy Fox,A fox learns a bedtime routine,Picture Books,4.7\n",
        encoding="utf-8",
    )
    result = MarketResearchService(str(dataset_dir)).analyze_idea(
        {
            "title": "A Brave Lantern",
            "premise": "A child helps a friend in a forest",
            "setting": "forest",
        }
    )

    assert result["basis"] == "dataset"
    assert result["confidence"] == "medium"
    assert any("not a live Amazon" in item for item in result["evidence"])


def test_full_auto_visual_review_receives_approved_reference_manifest_and_repair_budget():
    source = (
        Path(__file__).resolve().parents[1] / "app" / "services" / "studio_service.py"
    ).read_text(encoding="utf-8")

    assert '"--reference-manifest", str(project_dir / "references" / "reference_manifest.json")' in source
    assert '"--repair-rounds", "1"' in source
    assert '"--max-retries", str(params.get("max_image_retries", 3))' in source


def test_full_auto_art_stage_uses_book_trim_and_four_candidate_budget():
    source = (
        Path(__file__).resolve().parents[1] / "app" / "services" / "studio_service.py"
    ).read_text(encoding="utf-8")

    assert '"--trim", str(book.get("trim_size", "US_8_5_X_8_5"))' in source
    assert '"--max-retries", str(params.get("max_image_retries", 3))' in source
