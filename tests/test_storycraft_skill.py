from pathlib import Path
from app.services.idea_service import IdeaService
from app.services.picture_book_craft_tool import PictureBookCraftTool
from app.services.production_lessons_service import ProductionLessonsService
from app.services.story_director_service import StoryDirectorService
from app.services.storycraft_skill_service import StoryCraftSkillService


def test_explicit_narrative_form_is_never_overridden_by_history():
    selected = StoryCraftSkillService.select_narrative_form(
        {
            "narrative_form": "memory_nostalgia",
            "premise": "A child finds a letter from her grandmother.",
        },
        recent_forms=["memory_nostalgia", "mystery_reveal"],
    )
    assert selected["form"] == "memory_nostalgia"
    assert selected["source"] == "user"


def test_automatic_form_selection_avoids_recent_form_when_an_equally_useful_choice_exists():
    service = StoryCraftSkillService
    selected = service.select_narrative_form(
        {
            "genre": "fantasy",
            "premise": "A curious child follows a tiny light through an enchanted garden.",
            "central_conflict": "The child wants to find the source of the light.",
        },
        recent_forms=["wonder_discovery"],
    )
    assert selected["form"] != "wonder_discovery"
    assert selected["source"] == "adaptive"


def test_identity_is_read_as_a_compass_not_a_story_formula():
    identity = StoryCraftSkillService.extract_creative_identity(
        {
            "account_identity": {
                "name": "Moonlit House",
                "values": ["wonder", "tenderness"],
                "voice": "lyrical, warm, quietly witty",
                "private_account_id": "must-not-leak",
            },
            "creative_identity": {"voice": "should not win over account identity"},
        }
    )
    assert identity["name"] == "Moonlit House"
    assert identity["values"] == ["wonder", "tenderness"]
    assert identity["voice"] == "lyrical, warm, quietly witty"
    assert "private_account_id" not in identity


def test_story_brief_carries_narrative_form_and_account_identity():
    brief = StoryDirectorService().build_brief(
        {
            "title": "The Ten-Year Borrower",
            "premise": "A girl returns the same book every decade and never ages.",
            "genre": "mystery",
            "narrative_form": "mystery_reveal",
            "account_identity": {
                "name": "Moonlit House",
                "voice": "warm, mysterious, emotionally sincere",
                "values": ["memory", "wonder"],
            },
        },
        age_min=4,
        age_max=8,
        page_count=9,
    )
    assert brief.narrative_form == "mystery_reveal"
    assert brief.narrative_form_source == "user"
    assert brief.creative_identity["name"] == "Moonlit House"
    assert brief.to_dict()["narrative_form"] == "mystery_reveal"


def test_craft_blueprint_contains_identity_and_form_specific_guidance():
    idea = {
        "title": "The Ten-Year Borrower",
        "premise": "A girl returns a book every decade and never ages.",
        "genre": "mystery",
        "narrative_form": "mystery_reveal",
        "account_identity": {
            "name": "Moonlit House",
            "voice": "warm, mysterious, emotionally sincere",
            "values": ["memory", "wonder"],
        },
    }
    brief = StoryDirectorService().build_brief(
        idea, age_min=4, age_max=8, page_count=9
    )
    blueprint = PictureBookCraftTool().build_craft_blueprint(
        brief,
        idea,
        [],
        lessons={"recent_narrative_forms": ["quest_adventure"]},
    )
    combined = blueprint["system"] + "\n" + blueprint["user"]
    assert "NARRATIVE FORM: mystery_reveal" in combined
    assert "Moonlit House" in combined
    assert "compass, not a plot template" in combined
    assert "production slots" in combined.lower()
    assert blueprint["narrative_form"] == "mystery_reveal"


def test_narrative_form_history_is_saved_and_returned_for_next_book(tmp_path):
    service = ProductionLessonsService(path=tmp_path / "lessons.json")
    entry = service.entry_from_reports(
        {
            "title": "The Quiet Lighthouse",
            "brief": {"narrative_form": "memory_nostalgia"},
            "pages": [],
        }
    )
    service.record(entry)
    summary = service.summary()
    assert summary["recent_narrative_forms"] == ["memory_nostalgia"]
    assert "Recent narrative forms" in "\n".join(service.prompt_lines())


def test_skill_documents_are_present_and_selectively_loaded():
    service = StoryCraftSkillService()
    idea = {
        "narrative_form": "memory_nostalgia",
        "premise": "A child discovers an old keepsake that changes a family memory.",
    }
    brief = StoryDirectorService().build_brief(idea, age_min=4, age_max=8, page_count=9)
    context = service.build_writer_context(brief, idea, lessons={})
    assert "Identity is a compass" in context["system"]
    assert "Picture-book craft" in context["references"]
    assert "nostalgia" in context["references"].lower()
    assert context["narrative_form"] == "memory_nostalgia"



def test_idea_generation_does_not_invent_a_generic_emotional_lesson():
    idea = IdeaService()._normalise_idea(
        {
            "title": "The Window That Whistled",
            "premise": "A child wants to understand why the old window sings whenever the wind turns.",
            "setting": "A small house on a windy hill",
            "world": "The window carries a different note for each direction of the wind.",
            "central_conflict": "The child cannot tell whether the sound is a warning or a song.",
            "genre": "mystery",
            "characters": [
                {"name": "Iris", "role": "child protagonist", "visual_summary": "A child in a blue coat"},
                {"name": "Moss", "role": "companion", "visual_summary": "A small grey cat with a green ribbon"},
            ],
        },
        {},
        4,
        8,
        "en",
    )
    assert idea["emotional_core"] == ""
    assert idea["lesson_value"] == ""
    brief = StoryDirectorService().build_brief(idea, age_min=4, age_max=8, page_count=9)
    assert "kindness when it is hard" not in brief.logline.lower()


def test_configured_account_identity_is_a_fallback_and_request_identity_wins(tmp_path, monkeypatch):
    profile = tmp_path / "creative_identity.json"
    profile.write_text(
        '{"name": "The Hearth Press", "voice": "warm and lyrical", '
        '"values": ["wonder", "belonging"]}',
        encoding="utf-8",
    )
    monkeypatch.setenv("TALEFORGE_ACCOUNT_IDENTITY_FILE", str(profile))

    configured = StoryCraftSkillService.extract_creative_identity({})
    assert configured["name"] == "The Hearth Press"
    assert configured["voice"] == "warm and lyrical"

    request_identity = StoryCraftSkillService.extract_creative_identity(
        {"account_identity": {"name": "One-off imprint", "voice": "comic and brisk"}}
    )
    assert request_identity["name"] == "One-off imprint"
    assert request_identity["voice"] == "comic and brisk"

def test_deployment_inventory_requires_all_runtime_author_references():
    root = Path(__file__).resolve().parents[1]
    required = (
        ".agents/skills/taleforge-literary-author/references/identity-and-variety.md",
        ".agents/skills/taleforge-literary-author/references/narrative-forms.md",
        ".agents/skills/taleforge-literary-author/references/mystery-memory-emotion.md",
        ".agents/skills/taleforge-literary-author/references/picture-book-craft.md",
        ".agents/skills/taleforge-literary-author/references/revision-and-quality.md",
    )
    inventory = (root / "scripts" / "verify_upload.py").read_text(encoding="utf-8")
    for relative_path in required:
        assert (root / relative_path).is_file()
        assert f'"{relative_path}"' in inventory
