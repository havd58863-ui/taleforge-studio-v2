"""Semantic scene direction: one film-style shot contract per story page.

The planner reads scene meaning, not a single prompt template. It decides the
narrative function, event, focal point, staging, shot size, camera angle,
subject scale, lens and composition before any pixels are generated. It is
deterministic so it runs in tests and on Kaggle without an LLM.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SHOT_TYPES = ("extreme_wide", "wide", "medium_full", "medium", "close_up")
CAMERA_ANGLES = (
    "eye_level", "low_angle", "high_angle", "bird_eye",
    "over_the_shoulder", "side_profile",
)
NEGATIVE_SPACE_ZONES = (
    "top", "bottom", "left", "right",
    "top_left", "top_right", "bottom_left", "bottom_right",
)

SHOT_SUBJECT_BOX = {
    "extreme_wide": (0.42, 0.58, 0.58, 0.82),
    "wide": (0.34, 0.46, 0.66, 0.86),
    "medium_full": (0.30, 0.30, 0.70, 0.90),
    "medium": (0.26, 0.20, 0.74, 0.86),
    "close_up": (0.18, 0.05, 0.82, 0.72),
}
MAX_SUBJECT_AREA = {
    "extreme_wide": 0.14, "wide": 0.24, "medium_full": 0.44,
    "medium": 0.55, "close_up": 0.86,
}
SUBJECT_SCALE_TARGET = {
    "extreme_wide": 0.08, "wide": 0.16, "medium_full": 0.32,
    "medium": 0.42, "close_up": 0.62,
}
LENS_BY_SHOT = {
    "extreme_wide": "24mm wide lens", "wide": "28mm wide lens",
    "medium_full": "35mm lens", "medium": "50mm lens", "close_up": "85mm portrait lens",
}
PORTRAIT_GUARD_SHOTS = {"extreme_wide", "wide", "medium_full", "medium"}

_EXTREME_CLOSE = ("extreme close-up", "extreme close up", "macro", "detail of", "very close")
_CLOSE = ("close-up", "close up", "close on", "intimate close", "portrait of")
_CLOSE_CUES = (
    "face", "eyes", "eye", "tears", "tear", "smile", "frown", "cheek",
    "expression", "whisper", "whispers", "whispered", "hug", "hugs", "hugging",
)
_WIDE = (
    "wide establishing", "wide shot", "establishing shot", "long shot",
    "full shot", "panoramic", "panorama", "aerial view",
)
_WIDE_ENV = (
    "forest", "woods", "room", "bedroom", "kitchen", "attic", "library",
    "village", "street", "garden", "path", "river", "lake", "sea", "ocean",
    "mountain", "valley", "sky", "horizon", "landscape", "clearing", "field",
    "meadow", "bridge", "cottage", "house", "shop", "tent", "shore", "yard",
    "classroom", "hall", "window", "door", "rooftop",
)
_MEDIUM = (
    "medium shot", "medium full", "medium-full", "two-shot", "two shot",
    "waist-up", "waist up", "over-the-shoulder", "over the shoulder",
    "conversation", "dialogue", "at the table", "beside",
)
_INDOOR = {
    "room", "bedroom", "kitchen", "attic", "library", "classroom", "hall",
    "cottage", "house", "shop", "tent", "indoors", "inside", "window",
}
_OUTDOOR = {
    "forest", "woods", "garden", "path", "river", "lake", "sea", "ocean",
    "mountain", "valley", "sky", "clearing", "field", "meadow", "bridge",
    "shore", "yard", "street", "village", "outdoors", "outside",
}
_ACTION = {
    "walks": "walking", "runs": "running", "steps": "stepping", "lifts": "lifting",
    "opens": "opening", "closes": "closing", "holds": "holding", "reaches": "reaching",
    "looks": "looking", "turns": "turning", "listens": "listening", "climbs": "climbing",
    "crosses": "crossing", "finds": "finding", "carries": "carrying", "sits": "sitting",
    "stands": "standing", "waits": "waiting", "follows": "following", "points": "pointing",
    "waves": "waving", "hides": "hiding", "peeks": "peeking", "pushes": "pushing",
    "pulls": "pulling", "counts": "counting", "paints": "painting", "sings": "singing",
    "hums": "humming", "breathes": "breathing", "jumps": "jumping", "dances": "dancing",
    "kneels": "kneeling", "rises": "rising", "touches": "touching", "grips": "gripping",
    "leans": "leaning", "sleeps": "sleeping", "snags": "snagging", "falls": "falling",
    "tucks": "tucking", "stops": "stopping", "drinks": "drinking", "floats": "floating",
    "hovers": "hovering", "glows": "glowing", "shimmers": "shimmering",
}
_EMOTION = (
    ("afraid", "fear"), ("scared", "fear"), ("worried", "worry"), ("worry", "worry"),
    ("tears", "grief"), ("cry", "grief"), ("sad", "grief"), ("brave", "courage"),
    ("hope", "hope"), ("smile", "warmth"), ("laugh", "joy"), ("wonder", "awe"),
    ("awe", "awe"), ("curious", "curiosity"), ("gentle", "calm"), ("safe", "relief"),
    ("warm", "warmth"), ("dark", "tension"), ("shadow", "tension"), ("lost", "worry"),
)
_OBJECTS = (
    "lantern", "bud", "sock", "light", "cup", "gate", "vent", "key", "book",
    "thimble", "compass", "hand", "window", "door", "flower", "ribbon", "lamp",
    "shelf", "rug", "kettle", "blanket", "toy", "letter", "map",
)
_SETTINGS = (
    "forest", "room", "kitchen", "attic", "library", "garden", "path", "river",
    "village", "street", "clearing", "meadow", "bridge", "cottage", "house",
    "classroom", "hall", "rooftop", "shore", "sea", "ocean", "mountain",
)


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _has_phrase(text: str, phrases: Sequence[str]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(p)}(?!\w)", text) for p in phrases)


def _join(items: Iterable[str], fallback: str = "") -> str:
    values = [str(item).strip(" ,.;") for item in items if str(item).strip(" ,.;")]
    return ", ".join(dict.fromkeys(values)) or fallback


@dataclass
class ShotSpec:
    page: int
    shot_type: str
    camera_angle: str
    expression_and_pose: str
    negative_space_zone: str
    subject_mask: List[float]
    background_mask: List[float]
    subject_area_ratio: float
    environment_visible: bool
    spread: bool = False
    close_up_budget: int = 0
    notes: List[str] = field(default_factory=list)
    narrative_function: str = "establishing"
    event: str = ""
    focal_point: str = ""
    focal_detail: str = ""
    environment_weight: float = 0.5
    emotion: str = "calm"
    setting: str = ""
    foreground: str = ""
    midground: str = ""
    background: str = ""
    composition: str = ""
    lens: str = "35mm lens"
    subject_scale_target: float = 0.16
    cast: List[str] = field(default_factory=list)
    continuity: List[str] = field(default_factory=list)
    avoid: List[str] = field(default_factory=list)
    shot_rationale: str = ""
    prompt_extra: str = ""
    negative_extra: str = ""
    source_page_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @property
    def portrait_risk(self) -> bool:
        return (
            self.shot_type in PORTRAIT_GUARD_SHOTS
            and (self.subject_area_ratio > MAX_SUBJECT_AREA[self.shot_type]
                 or not self.environment_visible)
        )


class SceneDirectionService:
    """Plans one shot per story page and enforces close-up/variety budgets."""

    def __init__(self, close_up_ratio: float = 0.15) -> None:
        self.close_up_ratio = max(0.0, min(0.5, float(close_up_ratio)))

    def close_up_budget(self, page_count: int) -> int:
        return max(1, int(page_count * self.close_up_ratio))

    def plan(
        self,
        page: Dict[str, Any],
        index: int = 0,
        page_count: int = 24,
        spread: bool = False,
        text_position: str = "",
        characters: Optional[List[Dict[str, Any]]] = None,
    ) -> ShotSpec:
        shot, score, reasons = self._candidate(page, index, page_count, spread, characters or [])
        budget = self.close_up_budget(page_count)
        used = min(int(page.get("_close_up_used", 0) or 0), budget)
        if shot == "close_up" and used >= budget:
            shot = "medium_full" if _has_phrase(_text(page.get("scene")), tuple(_ACTION)) else "medium"
            reasons.append("close-up budget already used")
        if spread and shot == "close_up":
            shot = "wide"
            reasons.append("spread pages keep the environment readable")
        return self._build(page, index, shot, reasons, spread, text_position, characters or [])

    def plan_book(
        self,
        pages: Iterable[Dict[str, Any]],
        page_count: int = 24,
        text_positions: Optional[List[str]] = None,
        characters: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        rows = list(pages)
        count = max(1, int(page_count or len(rows)))
        budget = self.close_up_budget(count)
        candidates = [
            (*self._candidate(page, index, count, str(page.get("spread", "") or "") in ("left", "right"), characters or []), page)
            for index, page in enumerate(rows)
        ]
        close_candidates = [
            (score, index)
            for index, (shot, score, _reasons, page) in enumerate(candidates)
            if shot == "close_up" and index not in (0, len(candidates) - 1)
            and str(page.get("spread", "") or "") not in ("left", "right")
        ]
        selected_close = {index for _score, index in sorted(close_candidates, reverse=True)[:budget]}
        specs: List[ShotSpec] = []
        for index, (shot, score, reasons, page) in enumerate(candidates):
            spread = str(page.get("spread", "") or "") in ("left", "right")
            if index == 0 and not spread and shot not in ("extreme_wide", "wide"):
                shot = "wide"
                reasons.append("opening page establishes the place")
            if (
                index == len(candidates) - 1 and not spread
                and shot in ("close_up", "medium", "medium_full")
                and not _has_phrase(_text(page.get("scene")), _MEDIUM)
            ):
                shot = "wide"
                reasons.append("closing page resolves into the place")
            if shot == "close_up" and index not in selected_close:
                shot = "medium_full" if _has_phrase(_text(page.get("scene")), tuple(_ACTION)) else "medium"
                reasons.append("close-up downgraded by the book-wide budget")
            if spread and shot == "close_up":
                shot = "wide"
                reasons.append("spread page keeps spatial continuity")
            position = (
                text_positions[index % len(text_positions)]
                if text_positions else str(page.get("text_position", "") or "")
            )
            specs.append(self._build(page, index, shot, reasons, spread, position, characters or []))
        self._diversify(specs)
        self._ensure_close_up_shot(specs, rows, characters or [], budget)
        self._ensure_establishing_shot(specs)
        return {
            "schema": "taleforge.shot_plan.v2",
            "close_up_ratio": self.close_up_ratio,
            "close_up_budget": budget,
            "pages": [spec.to_dict() for spec in specs],
            "passed": all(not self.validate(spec) for spec in specs),
            "distribution": self._distribution(specs),
        }

    def apply_repair(self, spec: ShotSpec, repair: Dict[str, Any]) -> ShotSpec:
        if not repair:
            return spec
        data = spec.to_dict()
        new_shot = str(repair.get("shot_type") or "").strip()
        if new_shot in SHOT_TYPES and new_shot != spec.shot_type:
            geometry = self._geometry(new_shot, spec.negative_space_zone, spec.spread)
            data.update({
                "shot_type": new_shot,
                **geometry,
                "lens": LENS_BY_SHOT[new_shot],
                "composition": self._composition(new_shot, spec.setting, spec.focal_point),
                "shot_rationale": f"QA repair: {repair.get('reason', 'shot mismatch')}",
            })
        if repair.get("camera_angle") in CAMERA_ANGLES:
            data["camera_angle"] = repair["camera_angle"]
        for key in ("focal_point", "focal_detail", "foreground", "midground",
                    "background", "composition", "prompt_extra", "negative_extra"):
            if repair.get(key):
                data[key] = str(repair[key])
        if repair.get("subject_scale_target") is not None:
            data["subject_scale_target"] = float(repair["subject_scale_target"])
        if repair.get("avoid"):
            data["avoid"] = list(dict.fromkeys([*(data.get("avoid") or []), *repair["avoid"]]))
        data["notes"] = list(dict.fromkeys([*(data.get("notes") or []), "directed QA repair"]))
        return ShotSpec(**data)

    def validate(self, spec: ShotSpec) -> List[str]:
        problems: List[str] = []
        if spec.shot_type not in SHOT_TYPES:
            problems.append(f"unknown shot_type {spec.shot_type}")
        if spec.camera_angle not in CAMERA_ANGLES:
            problems.append(f"unknown camera_angle {spec.camera_angle}")
        if spec.negative_space_zone not in NEGATIVE_SPACE_ZONES:
            problems.append(f"unknown negative_space_zone {spec.negative_space_zone}")
        if len(spec.subject_mask) != 4:
            problems.append("subject_mask must be four normalised values")
        if spec.portrait_risk:
            problems.append(f"portrait guard: {spec.shot_type} subject covers {spec.subject_area_ratio:.0%}")
        if not spec.focal_point:
            problems.append("focal_point is empty")
        return problems

    def _candidate(self, page: Dict[str, Any], index: int, page_count: int,
                   spread: bool, characters: List[Dict[str, Any]]) -> Tuple[str, float, List[str]]:
        scene = _text(page.get("scene"))
        text = f"{scene} {_text(page.get('text'))}"
        scores = {shot: 0.0 for shot in SHOT_TYPES}
        reasons: List[str] = []
        if _has_phrase(scene, _EXTREME_CLOSE):
            scores["close_up"] += 7
            reasons.append("explicit extreme-close detail")
        if _has_phrase(scene, _CLOSE):
            scores["close_up"] += 5
            reasons.append("explicit close/detail cue")
        elif _has_phrase(text, _CLOSE_CUES):
            scores["close_up"] += 2
            reasons.append("face/emotion/detail cue")
        if _has_phrase(scene, _WIDE):
            scores["wide"] += 6
            scores["extreme_wide"] += 2
            reasons.append("explicit wide/establishing cue")
        if _has_phrase(text, _WIDE_ENV):
            scores["wide"] += 2
            scores["extreme_wide"] += 1
        if _has_phrase(scene, _MEDIUM):
            scores["medium"] += 6
            scores["medium_full"] += 2
            reasons.append("explicit medium/interaction cue")
        if _has_phrase(text, tuple(_ACTION)):
            scores["medium_full"] += 3
            scores["medium"] += 1
            reasons.append("physical action")
        if len(self._cast(text, characters)) >= 2:
            scores["medium"] += 2
            scores["medium_full"] += 1
            reasons.append("two-character interaction")
        if index == 0:
            scores["wide"] += 6
            scores["extreme_wide"] += 3
            reasons.append("opening establishing page")
        if index == page_count - 1:
            if _has_phrase(scene, _MEDIUM):
                reasons.append("closing interaction stays with the characters")
            else:
                scores["wide"] += 6
                scores["extreme_wide"] += 2
                reasons.append("closing page returns to the world")
        if spread:
            scores["wide"] += 5
            scores["extreme_wide"] += 2
            reasons.append("spread needs a readable environment")
        beat = _text(page.get("beat"))
        if beat in ("resolution", "image_of_hope", "hollow"):
            scores["wide"] += 1
        if beat in ("inciting", "turn", "climax", "dark_moment"):
            scores["medium_full"] += 1
            scores["close_up"] += 1

        if scores["close_up"] >= scores["wide"] + 3 and not spread:
            shot = "close_up"
        elif scores["extreme_wide"] >= max(scores.values()) and _has_phrase(text, _WIDE_ENV):
            shot = "extreme_wide"
        elif scores["wide"] >= max(scores.values()):
            shot = "wide"
        elif scores["medium"] >= scores["medium_full"]:
            shot = "medium"
        elif scores["medium_full"] > 0:
            shot = "medium_full"
        else:
            shot = "medium" if _has_phrase(text, _CLOSE_CUES) else "wide"
        return shot, float(scores[shot]), reasons or ["scene meaning and environment weight"]

    def _build(self, page: Dict[str, Any], index: int, shot: str, reasons: List[str],
               spread: bool, text_position: str, characters: List[Dict[str, Any]]) -> ShotSpec:
        scene = _text(page.get("scene"))
        text = f"{scene} {_text(page.get('text'))}"
        zone = self._zone(text_position, spread)
        geometry = self._geometry(shot, zone, spread)
        cast = self._cast(text, characters)
        focal = self._focal(text, cast, shot)
        setting = self._setting(text)
        emotion = self._emotion(text)
        staging = self._staging(text, setting, cast, focal, shot)
        angle = self._angle(text, shot)
        env_weight = {
            "extreme_wide": 0.90, "wide": 0.80, "medium_full": 0.58,
            "medium": 0.45, "close_up": 0.22,
        }[shot] + (0.08 if spread else 0.0)
        notes = list(dict.fromkeys(reasons + [
            f"shot {shot} at {angle}",
            f"subject target {SUBJECT_SCALE_TARGET[shot]:.0%} of frame",
        ]))
        if shot == "close_up":
            notes.append("close-up is budgeted; keep the place readable at the edges")
        if spread and zone in ("left", "right"):
            notes.append("text zone is outside the centre gutter")
        return ShotSpec(
            page=int(page.get("page", index + 1) or index + 1),
            shot_type=shot,
            camera_angle=angle,
            expression_and_pose=self._expression(page, text, shot, emotion),
            negative_space_zone=zone,
            subject_mask=geometry["subject_mask"],
            background_mask=[0.0, 0.0, 1.0, 1.0],
            subject_area_ratio=geometry["subject_area_ratio"],
            environment_visible=geometry["environment_visible"],
            spread=spread,
            close_up_budget=self.close_up_budget(24),
            notes=notes,
            narrative_function="establishing" if index == 0 else (
                "resolution" if _text(page.get("beat")) in ("resolution", "image_of_hope")
                else "emotional_detail" if shot == "close_up"
                else "environmental_context" if shot in ("wide", "extreme_wide") else "interaction"
            ),
            event=re.split(r"[.;]", scene or text, maxsplit=1)[0][:140],
            focal_point=focal,
            focal_detail="the texture and emotional detail of the focal object"
            if shot == "close_up" else "",
            environment_weight=round(min(0.95, env_weight), 2),
            emotion=emotion,
            setting=setting,
            foreground=staging["foreground"],
            midground=staging["midground"],
            background=staging["background"],
            composition=self._composition(shot, setting, focal),
            lens=LENS_BY_SHOT[shot],
            subject_scale_target=SUBJECT_SCALE_TARGET[shot],
            cast=cast,
            continuity=[
                "same face, same hair, same outfit and same body proportions as the approved reference",
                "same storybook medium and palette as every other page",
            ],
            avoid=self._avoid(shot),
            shot_rationale="; ".join(reasons),
            source_page_text=str(page.get("text", "") or ""),
        )

    @staticmethod
    def _cast(text: str, characters: List[Dict[str, Any]]) -> List[str]:
        found: List[str] = []
        for character in characters:
            names = [str(character.get("name", "") or "")] + [
                str(alias) for alias in character.get("aliases") or []
            ]
            for name in names:
                if name and _has_phrase(text, (name.lower(),)) and name not in found:
                    found.append(name)
        if found:
            return found
        for token in re.findall(r"\b[A-Z][a-z]{2,}\b", text):
            if token not in {"The", "Then", "When", "She", "He", "It", "A", "An"} and token not in found:
                found.append(token)
        return found

    @staticmethod
    def _focal(text: str, cast: List[str], shot: str) -> str:
        for obj in _OBJECTS:
            if _has_phrase(text, (obj,)):
                return f"the {obj}"
        return "the character's face and eyes" if shot == "close_up" else (
            f"{cast[0]} and the action" if cast else "the main action"
        )

    @staticmethod
    def _emotion(text: str) -> str:
        for word, emotion in _EMOTION:
            if _has_phrase(text, (word,)):
                return emotion
        return "calm"

    @staticmethod
    def _setting(text: str) -> str:
        for word in _INDOOR:
            if _has_phrase(text, (word,)):
                return f"interior {word}"
        for word in _OUTDOOR:
            if _has_phrase(text, (word,)):
                return f"exterior {word}"
        return "story world"

    @staticmethod
    def _staging(text: str, setting: str, cast: List[str], focal: str, shot: str) -> Dict[str, str]:
        foreground = ""
        for obj in _OBJECTS:
            if _has_phrase(text, (obj,)) and ("foreground" in text or shot == "close_up"):
                foreground = f"{obj} close to the lens in soft focus"
                break
        foreground = foreground or {
            "extreme_wide": "a low foreground detail framing the depth",
            "wide": "soft out-of-focus environmental detail at the frame edge",
            "medium_full": "nearest object or floor detail grounding the figure",
            "medium": "a small handled prop or edge of furniture",
            "close_up": "soft background bokeh, no competing foreground",
        }[shot]
        background = f"soft, simplified {setting} behind the subject" if shot == "close_up" else setting
        return {
            "foreground": foreground,
            "midground": _join([*cast, focal], "the character and the key action"),
            "background": background,
        }

    @staticmethod
    def _composition(shot: str, setting: str, focal: str) -> str:
        return {
            "extreme_wide": f"extreme wide establishing composition, tiny figures in the lower third, {setting} dominates, clear foreground/midground/background layers, leading lines toward {focal}",
            "wide": f"wide composition, figures on a third, generous space around them, {setting} readable, depth layers and a clear path to {focal}",
            "medium_full": f"medium-full composition, full bodies with breathing room, action line toward {focal}, environment still readable",
            "medium": f"medium two-shot/waist-up composition, faces on the upper third, gesture and eye-line between characters, {setting} behind",
            "close_up": "close-up composition, face and shoulders fill the frame, eyes on the upper third, shallow depth of field, quiet simplified background",
        }[shot]

    @staticmethod
    def _avoid(shot: str) -> List[str]:
        if shot in ("extreme_wide", "wide"):
            return ["portrait", "headshot", "character filling the frame", "blank studio background", "empty background", "camera-facing pose"]
        if shot in ("medium_full", "medium"):
            return ["extreme close-up", "tiny distant figure", "empty environment", "headshot"]
        return ["wide landscape", "full body", "tiny face", "empty background", "multiple unrelated characters"]

    @staticmethod
    def _angle(text: str, shot: str) -> str:
        if _has_phrase(text, ("bird's-eye", "bird eye", "aerial", "overhead", "from above the trees")):
            return "bird_eye"
        if _has_phrase(text, ("low angle", "from below", "from the grass", "looking up", "towering", "looms")):
            return "low_angle"
        if _has_phrase(text, ("high angle", "from above", "looking down", "down at")):
            return "high_angle"
        if _has_phrase(text, ("over-the-shoulder", "over the shoulder", "from behind", "behind her", "behind him")):
            return "over_the_shoulder"
        if _has_phrase(text, ("profile", "side view", "side-on", "in profile")):
            return "side_profile"
        return "eye_level"

    @staticmethod
    def _zone(text_position: str, spread: bool) -> str:
        value = str(text_position or "").strip().lower()
        return value if value in NEGATIVE_SPACE_ZONES else ("left" if spread else "bottom")

    @staticmethod
    def _geometry(shot: str, zone: str, spread: bool) -> Dict[str, Any]:
        subject = list(SHOT_SUBJECT_BOX[shot])
        if spread and zone in ("left", "top_left", "bottom_left"):
            subject = [min(1.0, x + 0.08) for x in subject]
        elif spread and zone in ("right", "top_right", "bottom_right"):
            subject = [max(0.0, x - 0.08) for x in subject]
        area = (subject[2] - subject[0]) * (subject[3] - subject[1])
        return {
            "subject_mask": [round(value, 4) for value in subject],
            "subject_area_ratio": round(area, 4),
            "environment_visible": shot != "close_up",
        }

    @staticmethod
    def _expression(page: Dict[str, Any], text: str, shot: str, emotion: str) -> str:
        expression = str(page.get("expression") or "").strip() or {
            "fear": "wide eyes, shoulders drawn in",
            "worry": "a small furrow between the brows",
            "grief": "shining eyes and a tight, brave mouth",
            "courage": "chin lifted, steady eyes",
            "hope": "a tentative, brightening expression",
            "warmth": "a soft, relieved smile",
            "joy": "an open, delighted laugh",
            "awe": "head tilted, eyes wide with wonder",
            "curiosity": "head tilted, eyes bright",
            "tension": "still shoulders, watchful eyes",
            "relief": "a long, quiet exhale",
        }.get(emotion, "an attentive, open expression")
        action = next((participle for verb, participle in _ACTION.items()
                       if _has_phrase(text, (verb,))), "")
        if action:
            pose = f"body {action}, hands and props engaged with the action"
        elif shot in ("wide", "extreme_wide"):
            pose = "small in the landscape, body turned toward the action rather than the camera"
        elif shot == "close_up":
            pose = "shoulders angled slightly away from the lens, eyes telling the emotional beat"
        else:
            pose = "grounded stance, body angled toward the page-turn"
        return f"{expression}; {pose}"

    @staticmethod
    def _diversify(specs: List[ShotSpec]) -> None:
        for index in range(1, len(specs) - 1):
            previous, current, following = specs[index - 1], specs[index], specs[index + 1]
            if current.shot_type == "close_up":
                continue
            if current.shot_type == previous.shot_type == following.shot_type:
                replacement = "medium" if current.shot_type == "wide" else "wide"
                geometry = SceneDirectionService._geometry(
                    replacement, current.negative_space_zone, current.spread
                )
                current.shot_type = replacement
                current.subject_mask = geometry["subject_mask"]
                current.subject_area_ratio = geometry["subject_area_ratio"]
                current.environment_visible = geometry["environment_visible"]
                current.lens = LENS_BY_SHOT[replacement]
                current.composition = SceneDirectionService._composition(
                    replacement, current.setting, current.focal_point
                )
                current.notes.append("shot variety adjusted to avoid three identical frames")

    def _ensure_close_up_shot(
        self,
        specs: List[ShotSpec],
        rows: List[Dict[str, Any]],
        characters: List[Dict[str, Any]],
        budget: int,
    ) -> None:
        """Keep identity readable when explicit close cues all land on spreads."""
        current = sum(1 for spec in specs if spec.shot_type == "close_up")
        target = min(max(1, budget), 2)
        if current >= target:
            return
        candidates: List[tuple[float, int]] = []
        for index, (spec, row) in enumerate(zip(specs, rows)):
            if index in (0, len(specs) - 1) or spec.spread or spec.shot_type == "close_up":
                continue
            scene = _text(row.get("scene"))
            text = f"{scene} {_text(row.get('text'))}"
            if not _has_phrase(text, _CLOSE_CUES):
                continue
            _shot, score, _reasons = self._candidate(row, index, len(rows), False, characters)
            candidates.append((score, index))
        for _score, index in sorted(candidates, reverse=True)[: target - current]:
            row = rows[index]
            reasons = ["identity close-up: face/emotion cue kept off a spread", "shot close_up"]
            specs[index] = self._build(
                row, index, "close_up", reasons, False,
                str(row.get("text_position", "") or ""), characters,
            )


    @staticmethod
    def _ensure_establishing_shot(specs: List[ShotSpec]) -> None:
        """A book needs one true establishing frame, even without a cue.

        If the semantic planner never found a landscape cue, widen the first
        environmental wide and give the reader the place before the action.
        """
        if not specs or any(spec.shot_type == "extreme_wide" for spec in specs):
            return
        for spec in specs:
            if spec.shot_type == "wide" and spec.environment_visible:
                geometry = SceneDirectionService._geometry(
                    "extreme_wide", spec.negative_space_zone, spec.spread
                )
                spec.shot_type = "extreme_wide"
                spec.subject_mask = geometry["subject_mask"]
                spec.subject_area_ratio = geometry["subject_area_ratio"]
                spec.environment_visible = geometry["environment_visible"]
                spec.subject_scale_target = SUBJECT_SCALE_TARGET["extreme_wide"]
                spec.lens = LENS_BY_SHOT["extreme_wide"]
                spec.composition = SceneDirectionService._composition(
                    "extreme_wide", spec.setting, spec.focal_point
                )
                spec.notes.append("opening establishing shot widened to place the world")
                return

    @staticmethod
    def _distribution(specs: List[ShotSpec]) -> Dict[str, int]:
        counts = {shot: 0 for shot in SHOT_TYPES}
        for spec in specs:
            counts[spec.shot_type] = counts.get(spec.shot_type, 0) + 1
        return counts
