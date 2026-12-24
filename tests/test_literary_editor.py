from dataclasses import dataclass
from types import SimpleNamespace

from app.services.literary_editor_service import edit_story
from app.services.llm_client import LLMResult


@dataclass
class Page:
    page: int
    text: str
    refrain: bool = False


BRIEF = SimpleNamespace(age_band="4-8", language="en", words_per_page=(10, 50), refrain="Step.")


class FakeLLM:
    def __init__(self, *answers):
        self.answers = list(answers)

    def complete(self, *args, **kwargs):
        return LLMResult(self.answers.pop(0), "fake", "fake", 0)


def _score(value):
    scores = ",".join(f'"{k}":{value}' for k in ("plot", "character", "emotion", "rhythm", "ending"))
    return '{"scores":{' + scores + '},"notes":["p1: weak"]}'


REVISION = '{"pages":[{"page":1,"text":"better"}]}'


def test_keeps_only_a_better_revision_that_passes_the_gates():
    pages = [Page(1, "old")]
    better, report = edit_story(FakeLLM(_score(5), REVISION, _score(7)), pages, BRIEF, lambda _: True)
    assert report["applied"] and better[0].text == "better"
    same, report = edit_story(FakeLLM(_score(7), REVISION, _score(6)), pages, BRIEF, lambda _: True)
    assert not report["applied"] and same[0].text == "old"
    same, report = edit_story(FakeLLM(_score(5), REVISION), pages, BRIEF, lambda _: False)
    assert not report["applied"] and same[0].text == "old"


def test_bad_model_answer_keeps_the_original():
    pages = [Page(1, "old")]
    same, report = edit_story(FakeLLM("not json"), pages, BRIEF, lambda _: True)
    assert same == pages and not report["applied"]
