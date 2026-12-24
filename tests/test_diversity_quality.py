import json

from app.services.diversity_registry_service import DiversityRegistryService
from app.services.idea_service import IdeaService
from app.services.manuscript_quality_service import ManuscriptQualityService
from app.services.output_history_service import HistorySnapshot
from app.services.market_opportunity_service import MarketOpportunityService
from app.services.market_research_service import MarketResearchService
from app.services.picture_book_craft_tool import PictureBookCraftTool
from app.services.story_director_service import StoryDirectorService


class FakeIdeaLLM:
    available = True
    model = "fake-writer"

    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def complete(self, system, user, **kwargs):
        self.calls.append((system, user, kwargs))
        return type("Result", (), {"text": json.dumps(self.payload)})()


def _brief(refrain="Small light, hold on."):
    return StoryDirectorService().build_brief(
        {"title": "Luna and the Lantern Forest", "setting": "forest"},
        age_min=4,
        age_max=8,
        page_count=6,
        refrain=refrain,
    )


def _good_pages(refrain):
    texts = [
        f'Luna walks quietly past old oak. Mint scent settles near blue stream. A bell rings beyond grey arch. Then she turns: "{refrain}"',
        "Luna steps slowly past tall pine. Cedar scent drifts near mossy well. A drum taps beyond stone wall. Next she listens onward toward quiet mill.",
        f'Luna drifts bravely past red boat. Rain scent curls near silver pond. A whistle calls beyond low branch. But she smiles: "{refrain}"',
        "Luna lingers lightly past empty bench. Bread scent rises near bright door. A chime hums beyond cold spring. Next she waits homeward toward winding path.",
        f'Luna wanders gently past sleeping fox. Resin scent spreads near open gate. A wren sings beyond green hill. Yet she rests: "{refrain}"',
        "Luna rests calmly past wide sky. Salt scent floats near still water. A flute whistles beyond brown barn. Next she follows skyward toward golden nest.",
    ]
    return [
        {"page": index, "text": text, "scene": f"Luna in a forest, page {index}"}
        for index, text in enumerate(texts, start=1)
    ]


def test_quality_gate_rejects_repetition_and_accepts_varied_pages():
    brief = _brief()
    good = _good_pages(brief.refrain)
    service = ManuscriptQualityService()
    craft = PictureBookCraftTool().critique_and_guide(good, brief)
    report = service.evaluate(
        good, brief, {"setting": "forest"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    assert report.passed, [finding.to_dict() for finding in report.findings]

    repeated = [dict(page, text="Luna walks past old oak. Luna walks past old oak.") for page in good]
    repeated_craft = PictureBookCraftTool().critique_and_guide(repeated, brief)
    rejected = service.evaluate(
        repeated, brief, {"setting": "forest"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        repeated_craft,
    )
    assert not rejected.passed
    assert any(finding.code == "repeated_phrase" for finding in rejected.findings)


def test_quality_gate_rejects_page_without_sensory_detail():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    pages[0]["text"] = "Luna walks past the old oak. She sees a blue arch. She turns home."
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages, brief, {"setting": "forest"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    assert any(finding.code == "no_sensory_detail" for finding in report.findings)


def test_quality_gate_rejects_a_sentence_ending_on_a_preposition():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    pages[0]["text"] = "Luna hears a sound from."
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages, brief, {"setting": "forest"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    assert any(
        finding.code == "incomplete_sentence" and finding.page == 1
        for finding in report.findings
    )


def test_quality_gate_accepts_a_shortened_central_object_reference():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    pages[0]["text"] = "Luna lifts the jewelry box from the warm dust. A bell rings beyond the arch."
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages, brief, {"setting": "forest", "central_object": "a velvet-lined jewelry box"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    assert not any(finding.code == "central_object_missing" for finding in report.findings)


def test_quality_gate_rejects_missing_central_object_and_unknown_character():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages, brief, {"setting": "forest", "central_object": "lantern"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    central = next(f for f in report.findings if f.code == "central_object_missing")
    assert central.severity == "warning"

    pages[0]["text"] += " Luna sees Barnaby near the arch."
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages, brief, {"setting": "forest"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    assert any(finding.code == "unregistered_character" for finding in report.findings)


def test_quality_gate_does_not_mistake_context_nouns_for_characters():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    pages[0]["text"] = (
        "His hand finds the Sofa Summit. Captain Whiskers purrs beside Luna. "
        "The warm light glows."
    )
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages,
        brief,
        {
            "title": "The Velvet Blanket Voyage",
            "logline": "Luna sails toward the Sofa Summit.",
            "setting": "a sofa summit",
        },
        [
            {"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"},
            {
                "name": "Captain Whiskers",
                "role": "companion",
                "visual_summary": "a tabby cat with a red bandana",
            },
        ],
        craft,
    )
    assert not any(finding.code == "unregistered_character" for finding in report.findings)


def test_diversity_registry_blocks_similar_titles_and_records_niches(tmp_path):
    path = tmp_path / "registry.json"
    service = DiversityRegistryService(path)
    registry = service.load()
    assert registry.titles == []
    assert registry.title_too_similar("The Cardboard Castle") is None

    from types import SimpleNamespace

    idea = {
        "title": "The Cardboard Castle",
        "characters": [{"name": "Leo"}],
        "central_object": "cardboard castle",
    }
    service.record(idea, SimpleNamespace(refrain="One small step."), niches=["moving_house"])
    reloaded = DiversityRegistryService(path).load()
    assert "The Cardboard Castle" in reloaded.titles
    assert "Leo" in reloaded.characters
    assert reloaded.recent_niches(1) == ["moving_house"]
    assert reloaded.title_too_similar("The Cardboard Kingdom") == "The Cardboard Castle"


def test_idea_generation_rejects_catalogue_repeats_and_picks_distinct_candidate():
    candidate = {
        "title": "The Quiet Lighthouse",
        "premise": "Mara wants the lighthouse beam to reach her brother at sea.",
        "setting": "a windy island in autumn",
        "world": "the lighthouse shows one true thing each night",
        "central_conflict": "Mara must choose between hiding the truth and guiding the boat home",
        "emotional_core": "honesty can be a kind of light",
        "lesson_value": "telling the truth helps people find their way",
        "genre": "adventure",
        "refrain": "One clear beam, one true thing.",
        "central_object": "brass key",
        "characters": [
            {"name": "Mara", "role": "child protagonist", "visual_summary": "girl in a yellow raincoat"},
            {"name": "Tomas", "role": "brother", "visual_summary": "boy in a blue sweater"},
        ],
    }
    duplicate = dict(candidate, title="The Cardboard Castle")
    duplicate_character = dict(
        candidate,
        title="The Bright Kite",
        characters=[
            {"name": "Leo", "role": "friend", "visual_summary": "boy in a red hat"},
            {"name": "Nina", "role": "friend", "visual_summary": "girl in a green scarf"},
        ],
    )
    llm = FakeIdeaLLM({"candidates": [duplicate, duplicate_character, candidate]})
    idea = IdeaService().generate_with_llm(
        llm,
        {"basis": "dataset", "selected_gap": {"trope": "bedtime_sleep"}, "gaps": [{"trope": "bedtime_sleep"}]},
        existing_titles=["The Cardboard Castle"],
        existing_characters=["Leo"],
        age_min=4,
        age_max=8,
        forbidden_niches=["moving_house"],
        forbidden_refrains=["One small step at a time."],
    )
    assert idea["title"] == "The Quiet Lighthouse"
    assert idea["diversity_score"] >= 0.75
    assert idea["selected_gap"]["trope"] == "bedtime_sleep"
    assert idea["idea_generation"]["candidate_count"] == 1


def test_market_opportunity_honours_recent_niche_exclusions(tmp_path):
    market = MarketResearchService(str(tmp_path))
    opportunity = MarketOpportunityService().build(
        market,
        HistorySnapshot(),
        excluded_tropes=["moving_house"],
    )
    assert opportunity.selected_gap["trope"] != "moving_house"
    assert "moving_house" not in opportunity.tropes


def test_production_lessons_persist_and_feed_the_next_prompt(tmp_path):
    from app.services.production_lessons_service import ProductionLessonsService

    service = ProductionLessonsService(path=tmp_path / "production_lessons.json")
    service.record({
        "title": "Luna",
        "market_gap": "quiet courage",
        "warning_codes": ["weak_page_turn", "central_object_missing"],
        "craft_score": 88,
        "editorial_score": 91,
    })
    service.record({
        "title": "Pip",
        "market_gap": "quiet courage",
        "warning_codes": ["weak_page_turn"],
        "craft_score": 92,
    })
    summary = service.summary()
    assert summary["entries"] == 2
    assert summary["recurring_warnings"][0] == {"code": "weak_page_turn", "count": 2}
    assert "weak_page_turn" in " ".join(service.prompt_lines())
    assert service.load()["entries"][-1]["title"] == "Pip"


def test_intended_refrain_is_not_counted_as_a_repeated_phrase():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    for index, page in enumerate(pages[:3], start=1):
        page["text"] = f"{brief.refrain} Page {index} hums softly."
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages,
        brief,
        {"setting": "forest"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    assert not any(finding.code == "repeated_phrase" for finding in report.findings)


def test_attribute_colour_applies_only_to_its_own_garment():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    pages[0]["text"] = (
        "Saffron rests her oversized boots on a wooden crate. "
        "Dry dust smells of old paper. What waits in the shadows?"
    )
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages,
        brief,
        {"setting": "forest"},
        [
            {
                "name": "Saffron",
                "role": "child protagonist",
                "visual_summary": "girl with yellow tunic and oversized boots",
            }
        ],
        craft,
    )
    assert not any(finding.code == "attribute_conflict" for finding in report.findings)


def test_quality_gate_allows_a_terminal_page_turn_ellipsis():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    pages[1]["text"] = (
        "Luna steps slowly past tall pine. Cedar scent drifts near mossy well. "
        "A drum taps beyond stone wall. Luna feels..."
    )
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages, brief, {"setting": "forest"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    assert not any(
        finding.code == "incomplete_sentence" and finding.page == 2
        for finding in report.findings
    )


def test_quality_gate_accepts_a_common_word_character_name():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    pages[0]["text"] = (
        "Button flops onto the rug. His button eye catches the light. "
        "Mint scent settles near the blue stream."
    )
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages, brief, {"setting": "forest"},
        [{"name": "Button", "role": "companion", "visual_summary": "rabbit with a button eye"}],
        craft,
    )
    assert not any(
        finding.code == "lowercase_name" and finding.page == 1
        for finding in report.findings
    )


def test_quality_gate_does_not_treat_a_place_title_as_a_character():
    brief = _brief()
    pages = _good_pages(brief.refrain)
    pages[0]["text"] = (
        "The Cupboard of Crumbs looms ahead, smelling of dusty yeast. "
        "Luna grips the cold handle. Mint scent settles near the blue stream."
    )
    craft = PictureBookCraftTool().critique_and_guide(pages, brief)
    report = ManuscriptQualityService().evaluate(
        pages, brief, {"setting": "forest"},
        [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}],
        craft,
    )
    assert not any(
        finding.code == "unregistered_character"
        and ("Cupboard" in finding.message or "Crumbs" in finding.message)
        for finding in report.findings
    )
