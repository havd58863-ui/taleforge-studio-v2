"""Phase 2 gate: model lock, craft direction, two-step extraction, strict gate."""
from __future__ import annotations

import json

import pytest

from app.services.editorial_review_service import EditorialReviewService
from app.services.llm_client import LLMClient, LLMError, LLMResult, WRITER_MODEL, strip_thinking_tags
from app.services.picture_book_craft_tool import PictureBookCraftTool
from app.services.story_director_service import StoryDirectorService
from app.services.story_writer_service import StoryWriterService


def _brief():
    idea = {
        "title": "Luna and the Lantern Forest",
        "setting": "forest",
        "world": "lantern forest",
        "premise": "A child chooses kindness when it is hard.",
    }
    return StoryDirectorService().build_trade_brief(
        idea, 4, 8, refrain="Small light, hold on."
    )


GOOD_TEXTS = [
    "Luna steps into the warm green light. She smells wet moss and sweet resin. "
    "A small bell rings once, bright and clear. She holds her breath and takes one step.",
    "Moss glows softly under her small boots. The cold air tastes of rain and stone. "
    "A tiny lantern hums beside the gate. Luna listens and walks softly into the dark.",
    "Rain taps a soft rhythm on the leaves. Luna feels the cold wind on her neck. "
    "A warm light flickers near the old bridge. She follows and won't look back.",
    "The forest hums a low and gentle song. Luna touches bark that feels warm and rough. "
    "A sweet smell drifts from the open gate. She steps through, warm lantern high.",
    "Cold mist curls around the sleeping stones. Luna hears a whisper in the dark grass. "
    "A bright star flickers above the tall trees. She lifts her chin, walking toward it.",
    "Soft rain sings against the wooden door. Luna tastes salt and sweet air on her lips. "
    "A warm glow waits beyond the quiet path. She breathes and opens the gate.",
    "Green light spills across the wet stone path. Luna smells bread and woodsmoke in the air. "
    "A small friend waits beside the bright door. She runs with warm, open heart.",
    "Dusk settles soft over the quiet village. Luna hears low bells and a warm hum. "
    "The cold air carries the smell of rain. She holds light and steps into morning.",
]


GOOD_SENTENCES = [
    [s.strip() for s in text.split(". ") if s.strip()]
    for text in GOOD_TEXTS
]
UNIQUE_TAILS = [
    "old oak", "blue stream", "grey arch", "quiet mill", "mossy well", "stone wall",
    "sleeping fox", "open gate", "tall pine", "warm window", "red boat", "small bridge",
    "silver pond", "low branch", "empty bench", "bright door", "cold spring", "winding path",
    "soft fern", "old barn", "quiet nest", "green hill", "still water", "wide sky",
]
UNIQUE_VERBS = [
    "waits", "listens", "breathes", "smiles", "steps", "rests", "looks", "stands",
]
REFRAIN_VERBS = ["waits", "listens", "breathes"]


DIVERSITY_VERBS = [
    "walks", "steps", "drifts", "listens", "lingers", "wanders", "rests", "breathes",
    "smiles", "turns", "follows", "crosses", "climbs", "waits", "watches", "gathers",
    "carries", "finds", "opens", "closes", "counts", "paints", "sings", "hums",
]
DIVERSITY_ADVERBS = [
    "quietly", "slowly", "softly", "lightly", "bravely", "gently", "eagerly", "calmly",
    "warily", "gladly", "steadily", "fondly", "carefully", "swiftly", "patiently", "proudly",
    "brightly", "warmly", "boldly", "merrily", "gently", "calmly", "softly", "lightly",
]
DIVERSITY_ADVERBS_2 = [
    "again", "onward", "homeward", "nearby", "alone", "together", "forward", "backward",
    "upward", "downward", "inward", "outward", "eastward", "westward", "northward",
    "southward", "sunward", "moonward", "seaward", "landward", "skyward", "earthward",
    "dreamward", "dayward",
]
DIVERSITY_SENSES = [
    "mint", "cedar", "rain", "bread", "resin", "salt", "clover", "smoke", "apple", "honey",
    "pine", "wool", "tea", "soap", "earth", "lavender", "ginger", "plum", "chalk", "snow",
    "grass", "cinnamon", "lemon", "oat",
]
DIVERSITY_SENSE_VERBS = [
    "settles", "wanders", "drifts", "curls", "rises", "hangs", "tumbles", "moves",
    "glides", "floats", "spreads", "lifts", "turns", "stirs", "breathes", "shifts",
    "gathers", "climbs", "falls", "waits", "lingers", "dances", "travels", "rests",
]
DIVERSITY_SOUNDS = [
    "a bell", "a drum", "a whistle", "a cricket", "a wren", "a chime", "a flute", "a brook",
    "a kite", "a clock", "a gate", "a wheel", "a kettle", "a fiddle", "a horn", "a sparrow",
    "a stream", "a wind", "a branch", "a bucket", "a coin", "a door", "a song", "a rattle",
]
DIVERSITY_SOUND_VERBS = [
    "rings", "taps", "calls", "answers", "echoes", "hums", "sings", "knocks", "whispers",
    "chimes", "drums", "whistles", "rattles", "breathes", "turns", "lifts", "falls", "wakes",
    "settles", "drifts", "pulses", "glows", "waves", "ends",
]
DIVERSITY_ACTIONS = [
    "turns", "listens", "smiles", "steps", "rests", "looks", "stands", "waits", "leans",
    "reaches", "follows", "opens", "closes", "carries", "finds", "counts", "paints",
    "sings", "hums", "breathes", "watches", "gathers", "crosses", "climbs",
]
DIVERSITY_ADJECTIVES = [
    "old", "blue", "grey", "quiet", "mossy", "stone", "sleeping", "open", "tall", "warm",
    "red", "small", "silver", "low", "empty", "bright", "cold", "winding", "soft", "brown",
    "green", "still", "wide", "golden",
]
DIVERSITY_NOUNS = [
    "oak", "stream", "arch", "mill", "well", "wall", "fox", "gate", "pine", "window",
    "boat", "bridge", "pond", "branch", "bench", "door", "spring", "path", "fern", "barn",
    "nest", "hill", "water", "sky",
]


def _good_pages(brief):
    """A deliberately varied 24-page test corpus that passes the diversity gate."""
    beats = [beat.name for beat in brief.beats for _ in beat.pages]
    refrain_pages = {3, 12, 20}
    pages = []
    for index in range(1, brief.page_count + 1):
        slots = [index * 4 + offset for offset in range(4)]
        tails = [
            f"{DIVERSITY_ADJECTIVES[slot % 12]} {DIVERSITY_NOUNS[(slot // 12) % 8]}"
            for slot in slots
        ]
        hook = "Then" if index % 2 else "Next"
        if index in refrain_pages:
            text = (
                f"Luna {DIVERSITY_VERBS[index - 1]} {DIVERSITY_ADVERBS[index - 1]} past {tails[0]}. "
                f"{DIVERSITY_SENSES[index - 1]} scent {DIVERSITY_SENSE_VERBS[index - 1]} near {tails[1]}. "
                f"{DIVERSITY_SOUNDS[index - 1].capitalize()} {DIVERSITY_SOUND_VERBS[index - 1]} "
                f"beyond {tails[2]}. {hook} she {DIVERSITY_ACTIONS[index - 1]}: \"{brief.refrain}\""
            )
        else:
            text = (
                f"Luna {DIVERSITY_VERBS[index - 1]} {DIVERSITY_ADVERBS[index - 1]} past {tails[0]}. "
                f"{DIVERSITY_SENSES[index - 1]} scent {DIVERSITY_SENSE_VERBS[index - 1]} near {tails[1]}. "
                f"{DIVERSITY_SOUNDS[index - 1].capitalize()} {DIVERSITY_SOUND_VERBS[index - 1]} "
                f"beyond {tails[2]}. {hook} she {DIVERSITY_ACTIONS[index - 1]} "
                f"{DIVERSITY_ADVERBS_2[index - 1]} toward {tails[3]}."
            )
        pages.append(
            {
                "page": index,
                "text": text,
                "scene": f"Luna in a forest near {tails[0]}, soft light on moss, page {index}",
                "beat": beats[index - 1],
                "refrain": index in refrain_pages,
            }
        )
    return pages


def _draft_text(pages):
    return "\n\n".join(f"PAGE {page['page']}: {page['text']}" for page in pages)


class FakeLLM:
    provider = "ollama"
    model = WRITER_MODEL
    num_ctx = 16384
    available = True

    def __init__(self, responses, model=None, available=True):
        self.responses = list(responses)
        self.model = model or WRITER_MODEL
        self.available = available
        self.calls = []
        self.require_calls = 0

    def complete(self, system, user, **kwargs):
        self.calls.append({"system": system, "user": user, **kwargs})
        if not self.responses:
            raise AssertionError("FakeLLM ran out of responses")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return LLMResult(
            text=response,
            model=self.model,
            provider=self.provider,
            latency_ms=1,
        )

    def require_writer_model(self):
        self.require_calls += 1


class _TagResponse:
    def __init__(self, models):
        self.models = models

    def raise_for_status(self):
        return None

    def json(self):
        return {"models": [{"name": name} for name in self.models]}


def test_phase2_model_lock_accepts_exact_ollama_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_BASE_URL", "http://ollama.test")
    monkeypatch.setenv("LLM_MODEL", WRITER_MODEL)
    monkeypatch.setattr(
        "app.services.llm_client.requests.get",
        lambda *args, **kwargs: _TagResponse([WRITER_MODEL]),
    )

    client = LLMClient()
    client.require_writer_model()
    assert client.status()["is_writer_model"] is True


def test_phase2_model_lock_rejects_wrong_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_BASE_URL", "http://ollama.test")
    monkeypatch.setenv("LLM_MODEL", "gemma4:12b")

    client = LLMClient()
    with pytest.raises(LLMError, match="LLM_MODEL"):
        client.require_writer_model()


def test_phase2_model_lock_rejects_missing_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_BASE_URL", "http://ollama.test")
    monkeypatch.setenv("LLM_MODEL", WRITER_MODEL)
    monkeypatch.setattr(
        "app.services.llm_client.requests.get",
        lambda *args, **kwargs: _TagResponse(["llama3.1:8b"]),
    )

    client = LLMClient()
    with pytest.raises(LLMError, match="not installed"):
        client.require_writer_model()


def test_phase2_ollama_uses_gemma_params_and_native_num_ctx(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_BASE_URL", "http://ollama.test")
    monkeypatch.setenv("LLM_MODEL", WRITER_MODEL)
    captured = {}

    class _ChatResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"message": {"content": "ok"}}

    def fake_post(url, data=None, headers=None, timeout=None):
        captured["url"] = url
        captured["payload"] = json.loads(data)
        return _ChatResponse()

    monkeypatch.setattr("app.services.llm_client.requests.post", fake_post)
    client = LLMClient()
    result = client.complete("system", "user", max_tokens=123, num_ctx=32768)

    assert result.text == "ok"
    assert captured["url"].endswith("/api/chat")
    payload = captured["payload"]
    assert payload["options"]["temperature"] == 1.0
    assert payload["options"]["top_p"] == 0.95
    assert payload["options"]["top_k"] == 64
    assert payload["options"]["num_ctx"] == 32768
    assert "format" not in payload
    assert "think" not in payload


def test_phase2_thinking_tags_are_cleaned_before_json():
    raw = '<|channel>thought\nsecret plan\n<|channel|>[{"page":1,"text":"hello"}]'
    assert "<|channel>" not in strip_thinking_tags(raw)
    from app.services.llm_client import extract_json

    assert extract_json(raw) == [{"page": 1, "text": "hello"}]


def test_phase2_blueprint_has_arc_hooks_word_limits_and_refrain():
    brief = _brief()
    blueprint = PictureBookCraftTool().build_craft_blueprint(brief, {"setting": "forest"}, [])
    text = f"{blueprint['system']}\n{blueprint['user']}"

    assert "32-PAGE PHYSICAL ARC" in text
    assert "PAGE-TURN HOOKS" in text
    assert "10-30" in text
    assert "50" in text
    assert "2-4 times" in text
    assert "Show, do not tell" in text
    assert "PAGE 1:" in text
    assert len(blueprint["page_map"]) == len(brief.beats)


def test_phase2_parse_draft_pages_keeps_page_markers_flat():
    parsed = PictureBookCraftTool.parse_draft_pages(
        "PAGE 1: First page text.\n\nPAGE 2: Second page text.\n\nPAGE 3: Third page text."
    )
    assert [page["page"] for page in parsed] == [1, 2, 3]
    assert parsed[1]["text"] == "Second page text."


def test_phase2_critique_is_page_specific_and_critical():
    brief = _brief()
    pages = _good_pages(brief)
    pages[0]["text"] = "word " * 60
    pages[0]["scene"] = "short"
    pages[2]["text"] = pages[1]["text"]
    pages[2]["scene"] = pages[1]["scene"]

    critique = PictureBookCraftTool().critique_and_guide(pages, brief)
    codes = {(note.page, note.code) for note in critique.notes}
    assert critique.critical is True
    assert (1, "hard_word_limit") in codes
    assert (1, "missing_illustration_cue") in codes
    assert any(note.code == "repeated_page" and note.page == 3 for note in critique.notes)
    assert any(note.page == 1 for note in critique.notes)


def test_phase2_two_step_writer_extracts_flat_pages_without_thinking_tags():
    brief = _brief()
    pages = _good_pages(brief)
    structure = "<|channel>thought\nprivate\n<|channel|>" + json.dumps(pages)
    llm = FakeLLM([_draft_text(pages), structure])

    written = StoryWriterService(llm, strict=True).write(
        brief, {"setting": "forest"}, [{"name": "Luna", "role": "young explorer",
                                         "visual_summary": "girl with yellow dress"}]
    )

    assert written["mode"] == "llm"
    assert len(written["pages"]) == brief.page_count
    assert llm.require_calls == 1
    assert llm.calls[0]["json_mode"] is False
    assert llm.calls[1]["json_mode"] is False
    assert all("<|channel>" not in page["text"] for page in written["pages"])
    assert written["craft"]["critical"] is False


def test_phase2_craft_loop_polishes_critical_pages():
    brief = _brief()
    good_pages = _good_pages(brief)
    bad_pages = [dict(page) for page in good_pages]
    bad_pages[0]["text"] = "Too short."
    llm = FakeLLM(
        [
            _draft_text(bad_pages),
            json.dumps(bad_pages),
            f"PAGE 1: {good_pages[0]['text']}",
        ]
    )

    written = StoryWriterService(llm, strict=True).write(brief, {"setting": "forest"}, [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}])

    assert len(llm.calls) == 3
    assert "Rewrite only the requested page" in llm.calls[2]["system"]
    assert "too_short" in llm.calls[2]["user"]
    assert written["craft"]["critical"] is False
    assert written["pages"][0]["text"] == good_pages[0]["text"]


def test_phase2_validation_error_retries_with_a_corrected_prompt():
    brief = _brief()
    pages = _good_pages(brief)
    invalid = json.dumps([{"page": 1, "text": "missing scene"}])
    llm = FakeLLM([_draft_text(pages), invalid, json.dumps(pages)])

    written = StoryWriterService(llm, strict=True).write(brief, {"setting": "forest"}, [{"name": "Luna", "role": "young explorer", "visual_summary": "girl with yellow dress"}])

    assert len(written["pages"]) == brief.page_count
    assert len(llm.calls) == 3
    assert "VALIDATION ERROR FROM PREVIOUS ATTEMPT" in llm.calls[2]["user"]


def test_phase2_strict_mode_refuses_offline_scaffold():
    brief = _brief()
    llm = FakeLLM([], available=False)
    service = StoryWriterService(llm, strict=True)

    with pytest.raises(LLMError, match="STRICT_PRODUCTION"):
        service.write(brief, {"setting": "forest"}, [], use_llm=True)

    with pytest.raises(LLMError, match="STRICT_PRODUCTION"):
        service.write(brief, {"setting": "forest"}, [], use_llm=False)

    demo = service.write(
        brief, {"setting": "forest"}, [], use_llm=False, allow_offline=True
    )
    assert demo["mode"] == "offline"


def test_phase2_strict_editorial_gate_accepts_only_85_plus_and_zero_critical_warnings():
    brief = _brief()
    good = EditorialReviewService(strict=True).review(_good_pages(brief), brief)
    assert good.passed is True, [f.message for f in good.findings if f.severity == "error"]
    assert good.score >= 85
    assert good.critical_findings == []

    weak_pages = []
    for index, page in enumerate(_good_pages(brief), start=1):
        text = "A child walks along a path. The path is long. The child walks on. The path goes home."
        if index in {3, 12, 20}:
            text = f"{text} {brief.refrain}"
        weak_pages.append({**page, "text": text})

    weak = EditorialReviewService(strict=True).review(weak_pages, brief)
    assert weak.passed is False
    assert weak.score < 85 or weak.critical_findings
    assert weak.critical_findings


def test_craft_tolerates_four_word_drift_and_two_refrains():
    brief = _brief()
    pages = _good_pages(brief)
    pages[0]["text"] = "Luna walks past the old oak tree."
    # Keep two refrain occurrences: the 2-4 range is valid for a read-aloud book.
    pages[1]["text"] = pages[1]["text"].replace(f' "{brief.refrain}"', "")
    critique = PictureBookCraftTool().critique_and_guide(pages, brief)
    codes = {note.code for note in critique.notes}
    assert "too_short" not in codes
    assert "refrain_count" not in codes


def test_deterministic_text_repairs_are_removed():
    for name in (
        "_repair_terminal_ellipsis",
        "_repair_attribute_colors",
        "_repair_dangling_prepositions",
        "_ensure_sensory_detail",
    ):
        assert not hasattr(StoryWriterService, name), f"deterministic repair remains: {name}"
