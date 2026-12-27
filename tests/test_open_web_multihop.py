"""Regression tests for general Wikipedia multi-hop entity/relation resolution."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import open_web


class _FakeResponse:
    def __init__(self, status_code: int = 200, *, payload=None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _FakeWikiClient:
    """Minimal fake MediaWiki API shared by the two synthetic multi-hop scenarios."""

    extracts = {
        "Louvre": "The Louvre is a national art museum in Paris.",
        "Old Museum": "The Old Museum is a museum in Paris.",
        "Louvre Pyramid": (
            "The Louvre Pyramid is a large glass entrance pyramid designed by the "
            "Chinese-American architect I. M. Pei in the courtyard of the Louvre."
        ),
        "I. M. Pei": "I. M. Pei (April 26, 1917 – May 16, 2019) was a Chinese-American architect.",
        "Alpha Observatory": (
            "The Alpha Observatory is a space telescope named after the astrophysicist "
            "Ada Starfinder. It launched in 1999."
        ),
        "Beta Telescope": "The Beta Telescope is a space telescope that launched in 2003.",
        "Ada Starfinder": "Ada Starfinder (19 October 1910 – 1 January 1995) was an astrophysicist.",
    }
    wikitext = {
        "Louvre": "{{Infobox museum\n| architect = [[Some Earlier Architect]]\n}}",
        "Old Museum": "{{Infobox museum\n| architect = [[Wrong Person]]\n}}",
        "Louvre Pyramid": "{{Infobox building\n| architect = [[I. M. Pei]]\n}}",
        "Alpha Observatory": "{{Infobox telescope\n| named_after = [[Ada Starfinder]]\n}}",
        "Beta Telescope": "{{Infobox telescope\n}}",
    }

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url: str, params=None):
        params = params or {}
        action = params.get("action")
        if action == "opensearch":
            search = str(params.get("search") or "")
            hits = [t for t in self.extracts if t.lower() == search.lower()]
            return _FakeResponse(200, payload=[search, hits[:3], [""] * len(hits[:3]), []])
        if action == "query" and params.get("list") == "search":
            sr = str(params.get("srsearch") or "")
            low = sr.lower()
            hits: list[str] = []
            if "pyramid" in low:
                hits.append("Louvre Pyramid")
            if "old museum" in low:
                hits.append("Old Museum")
            if "alpha observatory" in low:
                hits.append("Alpha Observatory")
            if "beta telescope" in low:
                hits.append("Beta Telescope")
            if "i. m. pei" in low:
                hits.append("I. M. Pei")
            if "ada starfinder" in low:
                hits.append("Ada Starfinder")
            return _FakeResponse(
                200,
                payload={
                    "query": {
                        "search": [
                            {"title": t, "snippet": self.extracts.get(t, "")}
                            for t in dict.fromkeys(hits)
                        ]
                    }
                },
            )
        if action == "query" and "extracts" in str(params.get("prop") or ""):
            titles = [t.strip() for t in str(params.get("titles") or "").split("|") if t.strip()]
            pages = {}
            for idx, title in enumerate(titles, start=1):
                if title in self.extracts:
                    pages[str(idx)] = {"title": title, "extract": self.extracts[title]}
                else:
                    pages[str(idx)] = {"title": title, "missing": ""}
            return _FakeResponse(200, payload={"query": {"pages": pages}})
        if action == "query" and "revisions" in str(params.get("prop") or ""):
            titles = [t.strip() for t in str(params.get("titles") or "").split("|") if t.strip()]
            pages = {}
            for idx, title in enumerate(titles, start=1):
                if title in self.wikitext:
                    pages[str(idx)] = {
                        "title": title,
                        "revisions": [{"slots": {"main": {"*": self.wikitext[title]}}}],
                    }
                else:
                    pages[str(idx)] = {"title": title, "missing": ""}
            return _FakeResponse(200, payload={"query": {"pages": pages}})
        return _FakeResponse(404, payload={})


def test_wiki_entity_variants_and_descriptive_queries() -> None:
    assert open_web._wiki_entity_variants("NASA's Chandra X-ray Observatory") == [
        "Chandra X-ray Observatory"
    ]
    assert open_web._wiki_entity_variants("Spitzer Space Telescope's") == [
        "Spitzer Space Telescope"
    ]
    river_q = (
        "How old was Example University when the person whom the longest river located "
        "entirely within Exampleland is named after was born?"
    )
    assert "longest river in Exampleland" in open_web._build_wiki_queries(
        river_q, ["Example University", "Exampleland"]
    )
    pyramid_q = "Who designed the glass entrance pyramid at the Grand Site?"
    assert "Grand Site pyramid" in open_web._build_wiki_queries(pyramid_q, ["Grand Site"])


def test_wiki_person_extraction_uses_etymology_and_lead_relations() -> None:
    wt = (
        "{{Infobox river\n"
        "| etymology = [[Fur trade]]r and [[Exploration|explorer]] "
        "[[Alex River (explorer)|Alex River]]\n"
        "}}"
    )
    q = "Who is the longest river named after?"
    assert open_web._extract_person_from_wikitext_or_lead(wt, "", q.lower()) == "Alex River (explorer)"
    lead = "The Alpha Observatory is named after the astrophysicist Ada Starfinder. It launched in 1999."
    assert open_web._extract_person_from_wikitext_or_lead("", lead, "which astrophysicist is it named for?") == "Ada Starfinder"


def test_wiki_multihop_prefers_descriptive_subject_and_keeps_secondary_entity(monkeypatch) -> None:
    monkeypatch.setattr(open_web, "_make_client", lambda _timeout: _FakeWikiClient())
    query = (
        "Who designed the glass entrance pyramid at the Louvre? Give the architect's birth year "
        "and the year the Old Museum officially opened as a museum."
    )
    results = open_web._search_wikipedia(query, time.monotonic() + 20)
    titles = [r["title"] for r in results]
    assert titles[0] == "I. M. Pei - Wikipedia", results
    assert "Louvre Pyramid - Wikipedia" in titles, results
    assert "Old Museum - Wikipedia" in titles, results
    assert "Designed by I. M. Pei." in results[0]["snippet"]
    assert "Named after" not in results[0]["snippet"]
    assert "1917" in results[0]["snippet"]


def test_wiki_multihop_retains_secondary_query_entity(monkeypatch) -> None:
    monkeypatch.setattr(open_web, "_make_client", lambda _timeout: _FakeWikiClient())
    query = (
        "Which astrophysicist is the Alpha Observatory named for? Give the astrophysicist's birth "
        "year and the Beta Telescope's launch year."
    )
    results = open_web._search_wikipedia(query, time.monotonic() + 20)
    titles = [r["title"] for r in results]
    assert titles[0] == "Ada Starfinder - Wikipedia", results
    assert "Alpha Observatory - Wikipedia" in titles, results
    assert "Beta Telescope - Wikipedia" in titles, results
    assert "Named after Ada Starfinder." in results[0]["snippet"]
    assert "1910" in results[0]["snippet"]
