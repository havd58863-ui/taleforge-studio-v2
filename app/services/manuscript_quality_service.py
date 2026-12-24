"""Deterministic literary and continuity gate for a finished manuscript.

This gate is deliberately independent of the writer. It measures the text that
would be published: repeated n-grams, refrain occurrences, descriptor overuse,
language hazards, character continuity and the craft score. It never rewrites a
sentence; a failed page or manuscript must go back to the writer model.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from app.services.editorial_review_service import SENSORY, SENSORY_BY_LANGUAGE
from app.services.picture_book_craft_tool import CraftCritique, PictureBookCraftTool
from app.services.story_director_service import StoryBrief

WORD_TOLERANCE = 4
REFRAIN_MIN = 2
REFRAIN_MAX = 4

STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "my",
    "his", "her", "its", "their", "is", "are", "was", "were", "be", "been", "as",
    "at", "by", "from", "that", "this", "it", "he", "she", "they", "we", "you",
    "i", "not", "no", "but", "so", "then", "when", "while", "into", "over",
    "under", "again", "very", "too", "just", "can", "will", "would", "could",
    "should", "has", "have", "had", "do", "does", "did", "there", "here",
    "one", "two", "three", "all", "every", "some", "any", "more", "most",
}

DESCRIPTOR_WORDS = {
    "warm", "cold", "soft", "rough", "bright", "dark", "gentle", "quiet",
    "little", "small", "big", "old", "new", "golden", "sweet", "sad", "happy",
    "still", "empty", "full", "tiny", "huge", "bright", "deep", "light",
}

OBJECT_TERMS = {
    "truck", "lorry", "car", "train", "boat", "kite", "lantern", "map", "key",
    "bell", "star", "seed", "castle", "box", "toy", "ribbon", "crown", "throne",
    "ball", "basket", "blanket", "clock", "drum", "hat", "kite", "ladder",
    "letter", "mirror", "paint", "paper", "pencil", "rope", "scarf", "shell",
    "shoe", "spoon", "stone", "string", "tape", "umbrella", "wand", "wheel",
}

ANIMAL_TERMS = {
    "bear", "rabbit", "bunny", "fox", "owl", "mouse", "cat", "dog", "dragon",
    "unicorn", "bird", "whale", "frog", "lion", "tiger", "elephant", "puppy",
    "kitten", "horse", "sheep", "duck", "goose", "penguin", "monkey", "turtle",
}

COLOR_WORDS = {
    "yellow", "blue", "red", "green", "brown", "black", "white", "pink",
    "purple", "orange", "grey", "gray", "gold", "golden", "silver",
}

GARMENT_WORDS = {
    "overalls", "dress", "coat", "hat", "scarf", "bow", "ribbon", "boots",
    "shoes", "shirt", "sweater", "jacket", "crown", "cape", "gloves", "pyjamas",
}

IGNORED_CAPITALIZED = {
    "The", "Then", "She", "He", "It", "But", "And", "When", "Now", "So",
    "As", "If", "We", "You", "One", "Two", "Three", "Cardboard", "Castle",
    "Kingdom", "Street", "Forest", "River", "Mountain", "Ocean", "Garden",
    "CRASH", "RIIIIIP", "RIIIP", "Page", "PAGE",
    "His", "Her", "Its", "Their", "Our", "My", "Your", "This", "That",
    "These", "Those", "There", "They", "What", "Who", "Where", "Why",
    "How", "Look", "Come", "Let", "Could", "Would", "Should", "Can",
    "Will", "Do", "Did", "Does", "Have", "Has", "Had", "Was", "Were",
    "Is", "Are", "Be", "Been", "Being", "If", "Or", "For", "With",
    "Without", "From", "By", "To", "Of", "Into", "Over", "Under",
    "Through", "Around", "Across", "Behind", "Before", "After", "Inside",
    "Outside", "Between", "Against", "Along", "Toward", "Towards", "Beyond",
    "Above", "Below", "Near", "Far", "Here", "Every", "Each", "Some",
    "Any", "All", "Both", "Few", "Many", "Much", "More", "Most", "Other",
    "Another", "Such", "Same", "Own", "Only", "Just", "Very", "Too",
    "Also", "Again", "Once", "Twice", "First", "Last", "Next", "Soon",
    "Later", "Suddenly", "Finally", "Yes", "No", "Not", "Up", "Down",
}

NON_NAME_PRECEDERS = {
    "the", "a", "an", "of", "at", "in", "on", "with", "to", "for", "from",
    "by", "into", "over", "under", "through", "and", "or", "but", "his",
    "her", "its", "their", "my", "your", "our", "this", "that", "these",
    "those", "some", "any", "every", "each",
}

ROLE_NAMES = {
    "Mom", "Mum", "Dad", "Mama", "Papa", "Mother", "Father", "Grandma",
    "Grandpa", "Nana", "Pops", "Aunt", "Uncle", "Teacher",
}

DIRECT_MORAL_RE = re.compile(
    r"\b(?:he|she|they|the child|[A-Z][a-z]+)\s+"
    r"(?:realizes|realises|learns|learned|understands|understood|discovers|discovered)\b",
    re.IGNORECASE,
)
MORAL_LABEL_RE = re.compile(r"\b(?:the lesson|the moral|that is why|this shows)\b", re.IGNORECASE)
MYSTERY_RE = re.compile(r"\b(?:something is hiding|a secret|the mystery|hidden)\b", re.IGNORECASE)
MYSTERY_RESOLUTION_RE = re.compile(
    r"\b(?:found|finds|opened|opens|lifted|lifts|revealed|reveals|under the flap)\b",
    re.IGNORECASE,
)
FINAL_PAGE_HOOK_RE = re.compile(
    r"\b(?:begins|starts|creaks|opens|awaits|stirs|glows)\b",
    re.IGNORECASE,
)


def _tokens(text: str) -> List[str]:
    return re.findall(r"[a-zà-ÿ0-9']+", (text or "").lower())


def _content_tokens(text: str) -> List[str]:
    return [token for token in _tokens(text) if token not in STOPWORDS and len(token) > 2]


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


@dataclass
class QualityFinding:
    code: str
    severity: str
    message: str
    page: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "page": self.page,
        }


@dataclass
class ManuscriptQualityReport:
    passed: bool
    findings: List[QualityFinding] = field(default_factory=list)
    craft: Dict[str, Any] = field(default_factory=dict)
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "findings": [finding.to_dict() for finding in self.findings],
            "errors": [finding.to_dict() for finding in self.findings if finding.severity == "error"],
            "warnings": [finding.to_dict() for finding in self.findings if finding.severity == "warning"],
            "craft": self.craft,
            "metrics": self.metrics,
        }


class ManuscriptQualityService:
    """Measure what would be published, not what the writer intended."""

    min_craft_score = 80.0

    @staticmethod
    def sensory_words(language: str = "en") -> Set[str]:
        return SENSORY_BY_LANGUAGE.get(language, SENSORY) if language != "en" else SENSORY

    @staticmethod
    def opens_mystery(text: str) -> bool:
        return bool(MYSTERY_RE.search(text or ""))

    def evaluate(
        self,
        pages: List[Dict[str, Any]],
        brief: StoryBrief,
        idea: Optional[Dict[str, Any]] = None,
        characters: Optional[List[Dict[str, Any]]] = None,
        craft: Optional[CraftCritique] = None,
        llm: Any = None,
        use_llm: bool = False,
    ) -> ManuscriptQualityReport:
        idea = idea or {}
        characters = characters or list(idea.get("characters") or [])
        craft = craft or PictureBookCraftTool().critique_and_guide(pages, brief)
        findings: List[QualityFinding] = []
        texts = [str(page.get("text", "") or "") for page in pages]
        page_count = max(1, len(pages))

        ngrams = self._repeated_ngrams(texts, brief.refrain)
        for phrase, count in ngrams[:5]:
            if count > 3:
                findings.append(
                    QualityFinding(
                        "repeated_phrase",
                        "error",
                        f"phrase repeated {count} times: '{phrase}'",
                    )
                )

        descriptor_pages = self._descriptor_pages(pages)
        for word, count in descriptor_pages[:5]:
            if count >= max(6, int(page_count * 0.5)):
                findings.append(
                    QualityFinding(
                        "descriptor_overuse",
                        "error",
                        f"descriptor '{word}' appears on {count}/{page_count} pages",
                    )
                )

        refrain_count, refrain_pages = self._refrain_counts(texts, brief.refrain)
        if any(count > 1 for count in refrain_pages.values()):
            duplicated = sorted(page for page, count in refrain_pages.items() if count > 1)
            findings.append(
                QualityFinding(
                    "refrain_repeated_page",
                    "error",
                    f"refrain appears more than once on page(s): {', '.join(map(str, duplicated))}",
                )
            )
        if not (REFRAIN_MIN <= refrain_count <= REFRAIN_MAX):
            findings.append(
                QualityFinding(
                    "refrain_total",
                    "warning",
                    f"refrain appears {refrain_count} times in the full text; "
                    f"{REFRAIN_MIN}-{REFRAIN_MAX} recommended",
                )
            )
        refrain_pages_sorted = sorted(refrain_pages)
        if any(b == a + 1 for a, b in zip(refrain_pages_sorted, refrain_pages_sorted[1:])):
            findings.append(
                QualityFinding(
                    "refrain_consecutive_pages",
                    "error",
                    f"refrain appears on consecutive pages: {refrain_pages_sorted}",
                )
            )

        registered = {
            self._normalise_name(str(character.get("name", "")))
            for character in characters
            if str(character.get("name", "")).strip()
        }
        registered.discard("")
        sensory_words = self.sensory_words(brief.language)
        for index, text in enumerate(texts, start=1):
            if not text.strip():
                findings.append(QualityFinding("empty_page", "error", "page has no text", index))
                continue
            if not any(word in text.lower() for word in sensory_words):
                findings.append(
                    QualityFinding(
                        "no_sensory_detail",
                        "error",
                        "no concrete sensory detail on this page",
                        index,
                    )
                )
            terminal_ellipsis = bool(re.search(r"(?:\.{3,}|…)\s*$", text)) and index < len(texts)
            if ("..." in text or "…" in text) and not terminal_ellipsis:
                findings.append(
                    QualityFinding(
                        "incomplete_sentence",
                        "error",
                        "ellipsis leaves a sentence unfinished; write a complete sentence",
                        index,
                    )
                )
            if re.search(
                r"\b(?:from|at|in|on|with|to|of|for|by|into|over|under|through)\s*[.!?]\s*$",
                text,
                re.I,
            ):
                findings.append(
                    QualityFinding(
                        "incomplete_sentence",
                        "error",
                        "sentence ends on a preposition; complete the thought",
                        index,
                    )
                )
            if brief.age_band in ("0-3", "3-5") and ";" in text:
                findings.append(
                    QualityFinding(
                        "semicolon",
                        "error",
                        "semicolons are not read-aloud punctuation for ages 3-5",
                        index,
                    )
                )
            for name in registered:
                display_name = name if name[:1].isupper() else name.title()
                lower = re.search(rf"(?<![A-Za-z]){re.escape(name.lower())}(?![A-Za-z])", text)
                capital = re.search(rf"(?<![A-Za-z]){re.escape(display_name)}(?![A-Za-z])", text)
                if lower and not capital:
                    findings.append(
                        QualityFinding(
                            "lowercase_name",
                            "error",
                            f"character name '{name}' must be capitalised",
                            index,
                        )
                    )
            if DIRECT_MORAL_RE.search(text) or MORAL_LABEL_RE.search(text):
                findings.append(
                    QualityFinding(
                        "direct_moral",
                        "error",
                        "the text states the lesson instead of showing it through action",
                        index,
                    )
                )

        findings.extend(self._open_mystery_findings(texts))
        findings.extend(self._continuity_findings(texts, idea, characters, registered, brief.refrain))
        if use_llm and llm is not None and getattr(llm, "available", False):
            findings.extend(self._llm_continuity_findings(texts, idea, characters, llm))

        craft_warnings = len([note for note in craft.notes if note.severity == "warning"])
        passed = (
            not [finding for finding in findings if finding.severity == "error"]
            and not craft.critical
            and craft.score >= self.min_craft_score
        )
        metrics = {
            "ngrams": [{"phrase": phrase, "count": count} for phrase, count in ngrams[:10]],
            "descriptor_pages": [{"word": word, "pages": count} for word, count in descriptor_pages[:10]],
            "refrain_count": refrain_count,
            "refrain_pages": refrain_pages,
            "registered_characters": sorted(registered),
            "page_count": page_count,
            "craft_score": craft.score,
            "craft_warnings": craft_warnings,
            "craft_critical": craft.critical,
            "min_craft_score": self.min_craft_score,
        }
        return ManuscriptQualityReport(
            passed=passed,
            findings=findings,
            craft=craft.to_dict(),
            metrics=metrics,
        )

    @staticmethod
    def _object_present(term: str, text: str) -> bool:
        normalized = re.sub(r"[^a-z0-9]+", " ", (term or "").lower()).strip()
        if not normalized:
            return True
        if normalized in text:
            return True
        words = [word for word in normalized.split() if word not in STOPWORDS and len(word) > 2]
        if len(words) < 2:
            return bool(re.search(rf"\b{re.escape(normalized)}\b", text))
        for size in (len(words), min(3, len(words)), 2):
            for start in range(0, len(words) - size + 1):
                if " ".join(words[start:start + size]) in text:
                    return True
        return False

    @staticmethod
    def _normalise_name(name: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()

    @staticmethod
    def _repeated_ngrams(texts: List[str], refrain: str) -> List[Tuple[str, int]]:
        refrain_tokens = tuple(_tokens(refrain))
        refrain_pattern = re.compile(re.escape(refrain.strip()), re.I) if refrain.strip() else None
        counts: Counter = Counter()
        for text in texts:
            if refrain_pattern:
                text = refrain_pattern.sub(" ", text)
            tokens = _tokens(text)
            for size in range(3, 9):
                for index in range(0, len(tokens) - size + 1):
                    gram = tuple(tokens[index:index + size])
                    if len(gram) < size:
                        continue
                    if ManuscriptQualityService._inside_refrain(gram, refrain_tokens):
                        continue
                    counts[gram] += 1
        grouped: Dict[str, int] = {}
        for gram, count in counts.items():
            phrase = " ".join(gram)
            grouped[phrase] = max(grouped.get(phrase, 0), count)
        return sorted(grouped.items(), key=lambda item: (-item[1], item[0]))

    @staticmethod
    def _inside_refrain(gram: Tuple[str, ...], refrain_tokens: Tuple[str, ...]) -> bool:
        if not refrain_tokens:
            return False
        size = len(gram)
        for index in range(0, len(refrain_tokens) - size + 1):
            if refrain_tokens[index:index + size] == gram:
                return True
        return False

    @staticmethod
    def _descriptor_pages(pages: List[Dict[str, Any]]) -> List[Tuple[str, int]]:
        counts: Counter = Counter()
        for page in pages:
            tokens = set(_tokens(str(page.get("text", "") or "")))
            for word in tokens & DESCRIPTOR_WORDS:
                counts[word] += 1
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))

    @staticmethod
    def _refrain_counts(texts: Iterable[str], refrain: str) -> Tuple[int, Dict[int, int]]:
        needle = (refrain or "").strip()
        if not needle:
            return 0, {}
        total = 0
        per_page: Dict[int, int] = {}
        for page, text in enumerate(texts, start=1):
            count = len(re.findall(re.escape(needle), text, flags=re.IGNORECASE))
            if count:
                per_page[page] = count
                total += count
        return total, per_page

    @staticmethod
    def _open_mystery_findings(texts: List[str]) -> List[QualityFinding]:
        findings: List[QualityFinding] = []
        for index, text in enumerate(texts):
            if not MYSTERY_RE.search(text):
                continue
            # A concrete action on the last page is a deliberate series hook,
            # not a dangling mystery that could have been resolved earlier.
            if index == len(texts) - 1 and FINAL_PAGE_HOOK_RE.search(text):
                continue
            later = " ".join(texts[index + 1:])
            if MYSTERY_RESOLUTION_RE.search(later):
                continue
            findings.append(
                QualityFinding(
                    "open_mystery",
                    "error",
                    "a mystery is opened but never resolved in the story",
                    index + 1,
                )
            )
        return findings

    def _continuity_findings(
        self,
        texts: List[str],
        idea: Dict[str, Any],
        characters: List[Dict[str, Any]],
        registered: Set[str],
        refrain: str = "",
    ) -> List[QualityFinding]:
        findings: List[QualityFinding] = []
        all_text = " ".join(texts).lower()
        idea_text = " ".join(
            str(idea.get(key, "") or "")
            for key in ("title", "premise", "setting", "world", "central_conflict")
        ).lower()

        idea_objects = {term for term in OBJECT_TERMS if re.search(rf"\b{term}\b", idea_text)}
        explicit_object = re.sub(
            r"[.!?,;:]+$", "", str(idea.get("central_object", "") or "").strip().lower()
        ).strip()
        if explicit_object:
            idea_objects.add(explicit_object)
        for term in sorted(idea_objects):
            if not self._object_present(term, all_text):
                findings.append(
                    QualityFinding(
                        "central_object_missing",
                        "warning",
                        f"the idea's central object '{term}' never appears in the manuscript",
                    )
                )

        character_animals = {
            term
            for character in characters
            for term in ANIMAL_TERMS
            if re.search(rf"\b{term}\b", str(character.get("visual_summary", "")).lower())
        }
        text_animals = {term for term in ANIMAL_TERMS if re.search(rf"\b{term}\b", all_text)}
        if character_animals and text_animals - character_animals:
            findings.append(
                QualityFinding(
                    "character_type_conflict",
                    "error",
                    "the manuscript changes the character's species: "
                    f"registered {sorted(character_animals)}, text {sorted(text_animals)}",
                )
            )

        for character in characters:
            name = str(character.get("name", "")).strip()
            visual = str(character.get("visual_summary", "") or "").lower()
            if not name:
                continue
            if not visual:
                findings.append(
                    QualityFinding(
                        "missing_visual",
                        "error",
                        f"character '{name}' has no visual description",
                    )
                )
                continue
            for garment in GARMENT_WORDS:
                colors: set[str] = set()
                for match in re.finditer(rf"\b{garment}\b", visual):
                    clause = re.split(r"[;,]", visual[: match.start()])[-1]
                    clause = re.split(r"\band\b", clause)[-1]
                    colors |= {
                        color for color in COLOR_WORDS
                        if re.search(rf"\b{color}\b", clause)
                    }
                if not colors:
                    continue
                if re.search(rf"\b{garment}\b", all_text) and not any(
                    re.search(rf"\b{color}\b", all_text) for color in colors
                ):
                    findings.append(
                        QualityFinding(
                            "attribute_conflict",
                            "error",
                            f"{name}'s {garment} is described as {sorted(colors)} but the manuscript "
                            "does not keep that colour",
                        )
                    )

        context_tokens = {
            token
            for key in (
                "title", "logline", "premise", "setting", "world", "central_conflict",
                "central_object",
            )
            for token in _tokens(str(idea.get(key, "") or ""))
        }
        page_names = self._capitalised_names(
            texts, refrain, str(idea.get("title", "") or ""), context_tokens
        )
        registered_tokens = {
            token
            for character in characters
            for token in _tokens(str(character.get("name", "")))
        }
        for name in sorted(page_names):
            if self._normalise_name(name) not in registered and name.lower() not in registered_tokens:
                findings.append(
                    QualityFinding(
                        "unregistered_character",
                        "error",
                        f"character '{name}' appears in the story without a character card",
                    )
                )
        return findings

    @staticmethod
    def _capitalised_names(
        texts: List[str],
        refrain: str = "",
        title: str = "",
        context_tokens: Optional[Set[str]] = None,
    ) -> Set[str]:
        names: Set[str] = set()
        refrain_tokens = {token.lower() for token in _tokens(refrain)}
        title_tokens = {token.lower() for token in _tokens(title)} | set(context_tokens or ())
        for text in texts:
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                matches = list(re.finditer(r"\b[A-Z][a-z]{2,}\b", sentence))
                for index, match in enumerate(matches):
                    token = match.group(0)
                    if (
                        token in IGNORED_CAPITALIZED
                        or token.lower() in refrain_tokens
                        or token.lower() in title_tokens
                    ):
                        continue
                    if index == 0 and token not in ROLE_NAMES:
                        continue
                    before = sentence[: match.start()].rstrip().split()
                    if before and before[-1].lower().strip("\"'.,!?;:") in NON_NAME_PRECEDERS:
                        continue
                    names.add(token)
        return names

    @staticmethod
    def _llm_continuity_findings(
        texts: List[str],
        idea: Dict[str, Any],
        characters: List[Dict[str, Any]],
        llm: Any,
    ) -> List[QualityFinding]:
        system = (
            "You are a continuity editor for children's picture books. "
            "Return only JSON. Do not rewrite the story."
        )
        body = "\n".join(f"p{index}: {text}" for index, text in enumerate(texts, start=1))
        user = (
            "Compare the idea, character cards and manuscript. Report only real contradictions: "
            "central object/tool, animal/species, clothing/colour, unregistered characters, "
            "unresolved mysteries, incomplete sentences, semicolons, lower-case names or direct moralising.\n"
            f"IDEA: {idea}\nCHARACTERS: {characters}\nMANUSCRIPT:\n{body}\n"
            'Return {"findings":[{"code":"...","severity":"error|warning","message":"...","page":1}]}'
        )
        try:
            result = llm.complete(system, user, temperature=0.1, json_mode=True, max_tokens=900)
            payload = result.json()
            rows = payload.get("findings", []) if isinstance(payload, dict) else []
            findings: List[QualityFinding] = []
            for row in rows[:20]:
                if not isinstance(row, dict):
                    continue
                severity = "error" if row.get("severity") == "error" else "warning"
                findings.append(
                    QualityFinding(
                        str(row.get("code") or "llm_continuity"),
                        severity,
                        str(row.get("message") or "continuity issue"),
                        int(row["page"]) if str(row.get("page", "")).isdigit() else None,
                    )
                )
            return findings
        except Exception:
            return []
