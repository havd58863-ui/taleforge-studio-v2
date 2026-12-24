"""Market opportunity schema used to brief the idea generator.

The schema is the bridge between market evidence and a *new* book concept. It
records the open shelf, the crowded tropes, the audience, the BISAC/Google
Books/Open Library/Kaggle evidence and the history exclusions that make a title
or character new.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from app.services.output_history_service import HistorySnapshot


@dataclass
class MarketOpportunitySchema:
    generated_at: str
    basis: str
    sources: List[str]
    age_band: str
    language: str
    word_budget: tuple
    market_score: float
    verdict: str
    gaps: List[Dict[str, Any]]
    tropes: List[str]
    keywords: List[str]
    evidence: List[str]
    title_blacklist: List[str] = field(default_factory=list)
    character_blacklist: List[str] = field(default_factory=list)
    bisac_codes: List[str] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    selected_gap: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": "taleforge.market_opportunity.v1",
            "generated_at": self.generated_at,
            "basis": self.basis,
            "sources": list(self.sources),
            "age_band": self.age_band,
            "language": self.language,
            "word_budget": list(self.word_budget),
            "market_score": self.market_score,
            "verdict": self.verdict,
            "gaps": list(self.gaps),
            "tropes": list(self.tropes),
            "keywords": list(self.keywords),
            "evidence": list(self.evidence),
            "title_blacklist": list(self.title_blacklist),
            "character_blacklist": list(self.character_blacklist),
            "bisac_codes": list(self.bisac_codes),
            "constraints": list(self.constraints),
            "selected_gap": dict(self.selected_gap),
        }

    def write(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return target


class MarketOpportunityService:
    """Build a schema from a market index and the published-output history."""

    def build(
        self,
        market: Any,
        history: Optional[HistorySnapshot] = None,
        *,
        age_min: int = 3,
        age_max: int = 5,
        language: str = "en",
        word_budget: Optional[tuple] = None,
        bisac_codes: Optional[Iterable[str]] = None,
        excluded_tropes: Optional[Iterable[str]] = None,
    ) -> MarketOpportunitySchema:
        history = history or HistorySnapshot()
        index = market.build_index()
        gaps = market.gaps(12)
        excluded = {str(trope) for trope in (excluded_tropes or []) if str(trope)}
        available_gaps = [row for row in gaps if str(row.get("trope", "")) not in excluded]
        if not available_gaps:
            available_gaps = gaps
        selected_gap = dict(available_gaps[0]) if available_gaps else {}
        gaps = available_gaps[:6]
        top_tropes = [
            str(row.get("trope", ""))
            for row in gaps
            if row.get("trope")
        ][:6]
        keywords = [
            word for word, _count in index.keyword_frequency.most_common(30)
        ]
        sources = list(index.sources)
        evidence = [
            f"basis: {index.basis} ({index.items} sampled titles)",
            f"history: {len(history.titles)} published titles, "
            f"{len(history.characters)} recurring characters checked",
        ]
        evidence.extend(
            f"{row['trope']}: saturation {row.get('saturation', 0):.1%}, "
            f"opportunity {row.get('opportunity', 0)}"
            for row in gaps[:4]
        )
        if excluded:
            evidence.append(
                "recent niches excluded from this run: " + ", ".join(sorted(excluded))
            )
        if index.basis != "dataset":
            evidence.append(
                "no Kaggle/Google Books/Open Library dataset was parsed; "
                "the schema falls back to the curated baseline"
            )
        age_band = f"{int(age_min)}-{int(age_max)}"
        if word_budget is None:
            word_budget = (0, 100) if int(age_max) <= 3 else (400, 600) if int(age_min) < 5 else (600, 700)
        return MarketOpportunitySchema(
            generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            basis=index.basis,
            sources=sources,
            age_band=age_band,
            language=language,
            word_budget=tuple(word_budget),
            market_score=float(sum(row.get("opportunity", 0) for row in gaps[:3]) / max(1, min(3, len(gaps)))),
            verdict="open_shelf" if gaps else "needs_differentiation",
            gaps=gaps,
            tropes=top_tropes,
            keywords=keywords,
            evidence=evidence,
            title_blacklist=list(history.titles),
            character_blacklist=list(history.characters),
            bisac_codes=list(bisac_codes or []),
            selected_gap=selected_gap,
            constraints=[
                "invent a title not present in title_blacklist",
                "invent character names not present in character_blacklist",
                "use the open shelf, not a crowded trope",
                "produce a fresh concept, not a re-title of an existing book",
                f"write for ages {age_band} with a {word_budget[0]}-{word_budget[1]} word budget",
            ],
        )
