from __future__ import annotations

import io
import time
from pathlib import Path

import pytest
from PIL import Image

from app import create_app
from app.config import ProductionConfig, TestingConfig
from app.services.studio_service import StudioService, StudioError


@pytest.fixture()
def app(tmp_path):
    application = create_app(TestingConfig)
    application.config.update(
        TESTING=True,
        SECRET_KEY="dashboard-test-secret",
        STUDIO_DIR=str(tmp_path / "studio"),
        STUDIO_JOB_DIR=str(tmp_path / "jobs"),
        TALEFORGE_ACCESS_PIN="",
    )
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


def _create(client, title="Dashboard Book"):
    response = client.post(
        "/api/studio/projects",
        json={
            "title": title,
            "language": "en",
            "age_min": 4,
            "age_max": 8,
            "reading_direction": "ltr",
            "premise": "A child finds a lantern and chooses kindness.",
            "setting": "A whispering forest",
            "characters": "Luna | protagonist | a curious girl with a brass lantern",
        },
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()["project"]


def _pages():
    return [
        {
            "text": f"Page {index} Luna finds a warm lantern in the whispering forest.",
            "scene": f"Luna page {index}, forest lantern, soft warm light",
        }
        for index in range(1, 25)
    ]


def test_dashboard_and_new_book_form(client):
    page = client.get("/dashboard")
    assert page.status_code == 200
    assert b"TaleForge" in page.data
    assert b"new-book" in page.data

    created = client.post(
        "/studio/projects",
        data={
            "title": "Form Book",
            "language": "en",
            "age_min": "4",
            "age_max": "8",
            "reading_direction": "rtl",
            "premise": "A small hero learns to be brave.",
            "characters": "Nour | protagonist | a child with a red scarf",
        },
        follow_redirects=True,
    )
    assert created.status_code == 200
    assert "Form Book".encode() in created.data
    projects = list((Path(client.application.config["STUDIO_DIR"])).iterdir())
    assert len(projects) == 1
    project = projects[0]
    assert (project / "idea.json").exists()
    assert (project / "book.json").exists()
    assert (project / "project.json").exists()


def test_manuscript_upload_and_page_editor(client):
    project = _create(client)
    project_id = project["id"]
    response = client.post(
        f"/api/studio/projects/{project_id}/manuscript",
        json={"pages": _pages()},
    )
    assert response.status_code == 200
    assert response.get_json()["pages"] == 24

    edited = client.post(
        f"/api/studio/projects/{project_id}/pages",
        json={
            "pages": [
                {"text": f"Edited page {index} with a warm lantern.", "scene": f"Edited scene {index}"}
                for index in range(1, 25)
            ],
            "max_spreads": 3,
            "reading_direction": "rtl",
        },
    )
    assert edited.status_code == 200
    book = edited.get_json()["book"]
    assert book["pages"][0]["text"].startswith("Edited page 1")
    assert book["max_spreads"] == 3
    assert book["reading_direction"] == "rtl"
    assert "spread" in book["pages"][0]
    assert client.get(f"/studio/projects/{project_id}/pages").status_code == 200


def test_reference_upload_is_secure(client, tmp_path):
    project = _create(client, "Upload Book")
    project_id = project["id"]
    image = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(image, format="PNG")
    image.seek(0)
    response = client.post(
        f"/api/studio/projects/{project_id}/upload",
        data={"kind": "reference", "file": (image, "../../evil.png")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    payload = response.get_json()
    assert payload["filename"] == "evil.png"
    saved = Path(payload["path"]).resolve()
    project_dir = (Path(client.application.config["STUDIO_DIR"]) / project_id).resolve()
    assert saved.is_relative_to(project_dir)
    assert saved.parent.name == "references"
    assert not (tmp_path / "evil.png").exists()
    assert (project_dir / "reference_sheet.png").exists()


def test_pin_gate_protects_dashboard_and_api(app):
    app.config["TALEFORGE_ACCESS_PIN"] = "2468"
    client = app.test_client()
    assert client.get("/dashboard").status_code == 302
    assert client.get("/api/studio/jobs").status_code == 401
    assert client.get("/studio/login").status_code == 200
    login = client.post("/studio/login", data={"pin": "2468", "next": "/dashboard"})
    assert login.status_code == 302
    assert client.get("/dashboard").status_code == 200
    assert client.get("/api/studio/jobs").status_code == 200


def test_production_pin_cookie_works_on_tailnet_http(tmp_path):
    class TailnetProductionConfig(ProductionConfig):
        SECRET_KEY = "tailnet-login-test-secret-key-with-at-least-32-characters"
        TALEFORGE_ACCESS_PIN = "24681357"
        SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
        STUDIO_DIR = str(tmp_path / "studio")
        STUDIO_JOB_DIR = str(tmp_path / "jobs")

    application = create_app(TailnetProductionConfig)
    application.config.update(TESTING=True)
    client = application.test_client()
    base = "http://100.73.9.35:5000"
    login = client.post(
        "/studio/login",
        data={"pin": " 24681357 ", "next": "/dashboard"},
        base_url=base,
    )
    assert login.status_code == 302
    assert login.headers["Location"].endswith("/dashboard")
    assert "Secure" not in login.headers["Set-Cookie"]
    assert client.get("/dashboard", base_url=base).status_code == 200


def test_wrong_pin_stays_on_login(app):
    app.config["TALEFORGE_ACCESS_PIN"] = "2468"
    client = app.test_client()
    response = client.post("/studio/login", data={"pin": "0000", "next": "/dashboard"})
    assert response.status_code == 200
    assert "Invalid PIN".encode() in response.data
    assert client.get("/dashboard").status_code == 302


def test_background_job_is_sequential_and_persisted(client, app):
    project = _create(client, "Job Book")
    project_id = project["id"]
    response = client.post(f"/api/studio/projects/{project_id}/jobs", json={"action": "noop"})
    assert response.status_code == 202
    job = response.get_json()["job"]
    for _ in range(40):
        current = client.get(f"/api/studio/jobs/{job['id']}").get_json()["job"]
        if current["status"] in {"succeeded", "failed"}:
            break
        time.sleep(0.1)
    assert current["status"] == "succeeded"
    assert current["progress"] == 100
    assert Path(app.config["STUDIO_JOB_DIR"], f"{job['id']}.json").exists()
    listing = client.get(f"/api/studio/projects/{project_id}/jobs").get_json()["items"]
    assert any(item["id"] == job["id"] for item in listing)


def test_studio_project_directory_rejects_symlink_escape(tmp_path):
    root = tmp_path / "studio"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / "escape"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks are unavailable on this runner")

    service = StudioService(root=str(root))
    with pytest.raises(StudioError, match="project escapes"):
        service._project_dir("escape")


def test_downloads_are_scoped_to_project(client):
    project = _create(client, "Download Book")
    project_id = project["id"]
    project_dir = Path(client.application.config["STUDIO_DIR"]) / project_id
    pack = project_dir / "pack"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "book_interior.pdf").write_bytes(b"%PDF-1.4 dashboard test")
    listing = client.get(f"/api/studio/projects/{project_id}/downloads")
    assert listing.status_code == 200
    items = listing.get_json()["items"]
    item = next(item for item in items if item["name"] == "book_interior.pdf")
    downloaded = client.get(item["url"])
    assert downloaded.status_code == 200
    assert downloaded.data.startswith(b"%PDF")
    assert client.get(f"/studio/download/{project_id}/../project.json").status_code == 404
