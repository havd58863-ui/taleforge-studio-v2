"""Market data intake — real catalogue/bestseller rows into ``secure_data/datasets``.

Two providers, one output shape (a CSV/JSON the ``MarketResearchService`` already reads):

* **Kaggle** (primary, needs ``KAGGLE_USERNAME`` + ``KAGGLE_KEY``) — download bestseller and
  metadata datasets with the official API. This is the strongest signal: real sales ranks,
  categories and review counts.
* **Open Library** (public, no credentials) — the Open Library catalogue API. Thousands of
  published children's titles with subjects, first publication year and edition counts.
  It is catalogue data, not sales data, so it is labelled as such in the provenance file.

Whatever the provider, every intake writes ``provenance.json`` so the analysis can never
pretend a heuristic is market data:

    {"source": "openlibrary", "url": "...", "fetched_at": "...Z", "rows": 4000,
     "signal": "catalogue", "note": "..."}
"""
from __future__ import annotations

import csv
import json
import os
import time
import urllib.parse
import requests
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

USER_AGENT = "TaleForgeStudio/1.0 (children's book market research; contact: owner)"

# Children's-book datasets on Kaggle worth downloading (slug, why).
DEFAULT_KAGGLE_DATASETS: List[Dict[str, str]] = [
    {"ref": "sootersaalu/amazon-top-50-bestselling-books-2009-2019",
     "why": "Amazon top-50 bestsellers by year: the closest public proxy for 'what sells'"},
    {"ref": "dylanjcastillo/7k-books-with-metadata",
     "why": "7k books with category, rating and description text — broad demand baseline"},
    {"ref": "thedevastator/books-sales-and-ratings",
     "why": "sales and ratings, useful for price/quality positioning"},
]

# Subjects used when we fall back to the public catalogue.
DEFAULT_SUBJECTS: List[str] = [
    "picture_books", "children's_fiction", "bedtime", "juvenile_fiction",
    "friendship", "animals", "family", "fantasy", "bedtime_stories", "adventure",
]
DEFAULT_BISAC_CODES: List[str] = [
    "JUV001000",  # Juvenile Fiction / Action & Adventure
    "JUV002000",  # Juvenile Fiction / Animals
    "JUV013000",  # Juvenile Fiction / Family
    "JUV037000",  # Juvenile Fiction / Fantasy & Magic
    "JUV039060",  # Juvenile Fiction / Social Themes / Friendship
]
BISAC_QUERIES: Dict[str, str] = {
    "JUV001000": "juvenile fiction adventure",
    "JUV002000": "juvenile fiction animals",
    "JUV013000": "juvenile fiction family",
    "JUV037000": "juvenile fiction fantasy magic",
    "JUV039060": "juvenile fiction friendship",
}
SUBJECT_URL = "https://openlibrary.org/subjects/{subject}.json?limit={limit}&offset={offset}"
GOOGLE_BOOKS_URL = "https://www.googleapis.com/books/v1/volumes?q={query}&maxResults={limit}&startIndex={offset}"


@dataclass
class IntakeResult:
    provider: str
    files: List[str] = field(default_factory=list)
    rows: int = 0
    signal: str = "catalogue"
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"provider": self.provider, "files": self.files, "rows": self.rows,
                "signal": self.signal, "notes": self.notes}


class MarketDataService:
    """Fill ``secure_data/datasets`` from Kaggle (primary) or Open Library (public)."""

    def __init__(self, dataset_dir: Optional[str] = None) -> None:
        self.dataset_dir = Path(
            dataset_dir or os.getenv("KAGGLE_DATASET_PATH", "./secure_data/datasets")
        )

    # ---------------------------------------------------------------- provenance
    @property
    def provenance_path(self) -> Path:
        return self.dataset_dir / "provenance.json"

    def provenance(self) -> Dict[str, Any]:
        if not self.provenance_path.exists():
            return {}
        try:
            return json.loads(self.provenance_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _write_provenance(self, result: IntakeResult, extra: Optional[Dict[str, Any]] = None) -> None:
        self.dataset_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "source": result.provider,
            "signal": result.signal,
            "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rows": result.rows,
            "files": result.files,
            "notes": result.notes,
        }
        payload.update(extra or {})
        self.provenance_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------- kaggle
    def kaggle_ready(self) -> bool:
        try:
            from app.services.kaggle_service import KaggleService

            return bool(KaggleService().configured())
        except Exception:
            return False

    @staticmethod
    def _count_parsed_titles(paths: Iterable[Path]) -> int:
        """Count the records the market index will actually analyse."""
        from app.services.market_research_service import MarketResearchService

        reader = MarketResearchService()
        total = 0
        for path in paths:
            for record in reader._iter_records(Path(path)):
                if str(record.get("title", "") or "").strip():
                    total += 1
        return total

    def sync_from_kaggle(self, refs: Optional[Iterable[str]] = None) -> IntakeResult:
        """Download bestseller/metadata datasets with the official Kaggle API."""
        from app.services.kaggle_service import KaggleService

        service = KaggleService()
        if not service.configured():
            raise RuntimeError(
                "Kaggle is not configured: set KAGGLE_USERNAME and KAGGLE_KEY "
                "(from kaggle.json) — or use provider='openlibrary' for public catalogue data"
            )

        wanted = list(refs or [d["ref"] for d in DEFAULT_KAGGLE_DATASETS])
        result = IntakeResult(provider="kaggle", signal="bestsellers")
        downloaded_paths: List[Path] = []
        for ref in wanted:
            try:
                downloaded = service.download_dataset(ref, unzip=True)
                target = Path(str(downloaded.get("target", "")))
                files = [target / name for name in (downloaded.get("files") or [])]
                result.files.extend(str(path) for path in files)
                downloaded_paths.extend(files)
                result.notes.append(
                    f"{ref}: {len(files)} file(s), "
                    f"{int(downloaded.get('rows', 0) or 0)} raw record(s)"
                )
            except Exception as exc:  # one bad dataset must not stop the rest
                result.notes.append(f"{ref}: failed ({type(exc).__name__}: {exc})")

        result.rows = self._count_parsed_titles(downloaded_paths)
        result.notes.append(
            f"parsed titles counted for the market brief: {result.rows}"
        )
        self._write_provenance(result, {"datasets": wanted,
                                       "license_note": "respect each Kaggle dataset's licence"})
        return result

    def fetch_google_books(
        self,
        bisac_codes: Optional[Iterable[str]] = None,
        pages: int = 2,
        limit: int = 40,
        delay: float = 0.3,
    ) -> IntakeResult:
        """Fetch Google Books juvenile records and preserve the BISAC shelf code."""
        self.dataset_dir.mkdir(parents=True, exist_ok=True)
        rows: List[Dict[str, Any]] = []
        notes: List[str] = []
        seen: set = set()
        for code in list(bisac_codes or DEFAULT_BISAC_CODES):
            query = BISAC_QUERIES.get(code, "juvenile fiction")
            for page in range(max(1, pages)):
                url = GOOGLE_BOOKS_URL.format(
                    query=urllib.parse.quote(query), limit=limit, offset=page * limit
                )
                try:
                    payload = self._http_json(url)
                except Exception as exc:  # noqa: BLE001 - one provider must not stop the merge
                    notes.append(f"{code} p{page + 1}: failed ({exc})")
                    break
                items = payload.get("items") or []
                if not items:
                    break
                for item in items:
                    info = item.get("volumeInfo") or {}
                    title = str(info.get("title", "") or "").strip()
                    if not title or title.lower() in seen:
                        continue
                    seen.add(title.lower())
                    categories = [str(value) for value in (info.get("categories") or [])]
                    rows.append(
                        {
                            "title": title,
                            "description": str(info.get("description", "") or "")[:800],
                            "category": categories[0] if categories else query,
                            "bisac": code,
                            "rating": info.get("averageRating", ""),
                            "reviews": info.get("ratingsCount", ""),
                            "year": str(info.get("publishedDate", "") or "")[:4],
                            "author": ", ".join(info.get("authors") or []),
                            "source": "google_books",
                        }
                    )
                notes.append(f"{code} p{page + 1}: {len(items)}")
                time.sleep(delay)

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        target = self.dataset_dir / f"google_books_children_{stamp}.csv"
        fields = [
            "title", "description", "category", "bisac", "rating", "reviews",
            "year", "author", "source",
        ]
        with target.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        result = IntakeResult(
            provider="google_books",
            files=[str(target)],
            rows=len(rows),
            signal="catalogue",
            notes=notes[:24],
        )
        self._write_provenance(
            result,
            {
                "bisac_codes": list(bisac_codes or DEFAULT_BISAC_CODES),
                "signal_note": "Google Books is catalogue metadata, not sales data.",
            },
        )
        return result

    # -------------------------------------------------------------- openlibrary
    @staticmethod
    def _http_json(url: str, timeout: int = 45, retries: int = 3) -> Dict[str, Any]:
        parsed = urllib.parse.urlsplit(url)
        trusted_hosts = {"openlibrary.org", "www.googleapis.com"}
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("market data URL contains an invalid port") from exc
        if (
            parsed.scheme != "https"
            or parsed.hostname not in trusted_hosts
            or port not in (None, 443)
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise ValueError("market data requests require trusted HTTPS catalogue URLs")

        last: Optional[Exception] = None
        for attempt in range(max(1, retries)):
            try:
                response = requests.get(
                    url,
                    headers={"User-Agent": USER_AGENT},
                    timeout=timeout,
                    allow_redirects=False,
                )
                if response.is_redirect:
                    raise ValueError("catalogue API redirects are not followed")
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("catalogue API returned a non-object JSON payload")
                return payload
            except requests.RequestException as exc:
                last = exc
                if attempt + 1 < max(1, retries):
                    time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"request failed: {url} ({last})")

    def fetch_openlibrary(self, subjects: Optional[Iterable[str]] = None, pages: int = 4,
                          limit: int = 100, delay: float = 0.4) -> IntakeResult:
        """Pull published children's titles from the public Open Library catalogue."""
        subjects = list(subjects or DEFAULT_SUBJECTS)
        self.dataset_dir.mkdir(parents=True, exist_ok=True)

        rows: List[Dict[str, Any]] = []
        seen: set = set()
        used: List[str] = []
        for subject in subjects:
            for page in range(max(1, pages)):
                url = SUBJECT_URL.format(subject=urllib.parse.quote(subject), limit=limit,
                                         offset=page * limit)
                try:
                    payload = self._http_json(url)
                except Exception as exc:
                    used.append(f"{subject} p{page + 1}: failed ({exc})")
                    break
                works = payload.get("works") or []
                if not works:
                    break
                for work in works:
                    title = str(work.get("title", "") or "").strip()
                    if not title or title.lower() in seen:
                        continue
                    seen.add(title.lower())
                    authors = "; ".join(
                        str(a.get("name", "")).strip() for a in (work.get("authors") or [])
                        if a.get("name")
                    )
                    subject_tags = [str(s).strip() for s in (work.get("subject") or [])][:8]
                    year = work.get("first_publish_year") or ""
                    editions = work.get("edition_count") or ""
                    rows.append({
                        "title": title,
                        "description": ", ".join(subject_tags) or f"children's book {year}".strip(),
                        "category": subject_tags[0] if subject_tags else subject.replace("_", " "),
                        "year": year,
                        "editions": editions,
                        "author": authors,
                        "subject_source": subject,
                    })
                used.append(f"{subject} p{page + 1}: {len(works)}")
                time.sleep(delay)

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        target = self.dataset_dir / f"openlibrary_children_{stamp}.csv"
        with target.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["title", "description", "category",
                                                        "year", "editions", "author", "subject_source"])
            writer.writeheader()
            writer.writerows(rows)

        result = IntakeResult(provider="openlibrary", files=[str(target)], rows=len(rows),
                              signal="catalogue", notes=used[:24])
        self._write_provenance(result, {
            "url_template": SUBJECT_URL,
            "subjects": subjects,
            "signal_note": "Open Library is a catalogue (titles, subjects, editions) — not sales data. "
                           "Use Kaggle bestsellers for sales ranking.",
            "license_note": "Open Library data is published under CC0 for bibliographic records.",
        })
        return result

    # ---------------------------------------------------------------- dispatcher
    def sync_all(
        self,
        refs: Optional[Iterable[str]] = None,
        bisac_codes: Optional[Iterable[str]] = None,
    ) -> IntakeResult:
        """Merge Kaggle, Open Library and Google Books into one provenance record."""
        results: List[IntakeResult] = []
        if self.kaggle_ready():
            try:
                results.append(self.sync_from_kaggle(refs))
            except Exception as exc:  # noqa: BLE001 - the public catalogue remains usable
                results.append(IntakeResult(provider="kaggle", notes=[f"failed: {exc}"]))
        else:
            results.append(
                IntakeResult(provider="kaggle", notes=["Kaggle not configured; skipped"])
            )
        try:
            results.append(self.fetch_openlibrary())
        except Exception as exc:  # noqa: BLE001
            results.append(IntakeResult(provider="openlibrary", notes=[f"failed: {exc}"]))
        try:
            results.append(self.fetch_google_books(bisac_codes=bisac_codes))
        except Exception as exc:  # noqa: BLE001
            results.append(IntakeResult(provider="google_books", notes=[f"failed: {exc}"]))

        files = [path for result in results for path in result.files]
        rows = sum(int(result.rows or 0) for result in results)
        notes = [
            f"{result.provider}: {result.rows} rows, {len(result.files)} file(s)"
            for result in results
        ]
        combined = IntakeResult(
            provider="merged",
            files=files,
            rows=rows,
            signal="bestsellers+catalogue",
            notes=notes,
        )
        self._write_provenance(
            combined,
            {
                "providers": [result.provider for result in results],
                "bisac_codes": list(bisac_codes or DEFAULT_BISAC_CODES),
                "signal_note": "Merged Kaggle bestsellers, Open Library catalogue and Google Books catalogue.",
            },
        )
        return combined

    def sync(self, provider: str = "auto", refs: Optional[Iterable[str]] = None) -> IntakeResult:
        provider = (provider or "auto").lower()
        if provider == "kaggle":
            return self.sync_from_kaggle(refs)
        if provider == "openlibrary":
            return self.fetch_openlibrary()
        if provider == "google_books":
            return self.fetch_google_books()
        if provider == "auto":
            return self.sync_all(refs)
        raise ValueError(
            f"unknown provider: {provider} (kaggle | openlibrary | google_books | auto)"
        )

    # ------------------------------------------------------------------- status
    def status(self) -> Dict[str, Any]:
        files = sorted(p.name for p in self.dataset_dir.glob("*") if p.is_file()
                       and p.suffix.lower() in {".csv", ".json", ".jsonl"})
        return {
            "dataset_dir": str(self.dataset_dir),
            "kaggle_configured": self.kaggle_ready(),
            "files": files,
            "provenance": self.provenance(),
        }
