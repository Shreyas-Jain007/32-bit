"""Unit tests for open-web date-cutoff and conference-edition freshness resolution."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import open_web


class _FakeResponse:
    def __init__(self, status_code: int = 200, *, payload=None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


class _FakeResponseClient:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url: str):
        return _FakeResponse(404)

    def head(self, url: str):
        return _FakeResponse(404)


class _GoClient:
    cycles = [
        {"cycle": "1.27", "releaseDate": "2026-08-19", "eol": "2027-08-19", "lts": False},
        {"cycle": "1.26", "releaseDate": "2026-02-10", "eol": "2027-02-10", "lts": False},
        {"cycle": "1.25", "releaseDate": "2025-08-12", "eol": "2026-08-12", "lts": False},
        {"cycle": "1.24", "releaseDate": "2025-02-11", "eol": "2026-02-11", "lts": False},
        {"cycle": "1.23", "releaseDate": "2024-08-13", "eol": "2025-08-13", "lts": False},
    ]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url: str):
        if url == "https://endoflife.date/api/go.json":
            return _FakeResponse(200, payload=self.cycles)
        return _FakeResponse(404)

    def head(self, url: str):
        return _FakeResponse(200 if url.startswith("https://go.dev/") else 404)


class _AclClient:
    page = (
        '<a href="/volumes/2026.acl-long/">2026 long</a>'
        '<a href="/volumes/2026.acl-short/">2026 short</a>'
        '<a href="/volumes/2025.acl-long/">2025 long</a>'
        '<a href="/volumes/2025.acl-short/">2025 short</a>'
    )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url: str):
        if url == "https://aclanthology.org/venues/acl/":
            return _FakeResponse(200, text=self.page)
        return _FakeResponse(404)

    def head(self, url: str):
        return _FakeResponse(200 if url.startswith("https://aclanthology.org/") else 404)


def test_eol_release_freshness_parses_month_year_and_natural_queries(monkeypatch) -> None:
    open_web._OFFICIAL_REL_CACHE.clear()
    monkeypatch.setattr(open_web, "_make_client", lambda _timeout: _GoClient())

    cases = [
        ("What was the latest stable Go release as of December 2025", "https://go.dev/blog/go1.25", "2025-08-12"),
        ("What was the latest stable Go release series as of December 1, 2025", "https://go.dev/blog/go1.25", "2025-08-12"),
        ("What is the latest stable version of Go as of December 1, 2026", "https://go.dev/blog/go1.27", "2026-08-19"),
    ]
    for query, expected_url, expected_date in cases:
        results = open_web._search_endoflife_releases(query, time.monotonic() + 10)
        assert results, query
        assert results[0]["url"] == expected_url, (query, results)
        assert results[0]["date"] == expected_date, (query, results)


def test_eol_two_newest_series_returns_both_official_sources(monkeypatch) -> None:
    open_web._OFFICIAL_REL_CACHE.clear()
    monkeypatch.setattr(open_web, "_make_client", lambda _timeout: _GoClient())
    query = (
        "As of March 1, 2025, on what dates did the two newest Go feature series first become stable? "
        "Give the newest date first and cite the official Go announcements."
    )
    results = open_web._search_endoflife_releases(query, time.monotonic() + 10)
    assert [r["url"] for r in results[:2]] == [
        "https://go.dev/blog/go1.24",
        "https://go.dev/blog/go1.23",
    ], results


def test_eol_two_newest_sqlite_series_respects_as_of_cutoff(monkeypatch) -> None:
    open_web._OFFICIAL_REL_CACHE.clear()
    monkeypatch.setattr(open_web, "_make_client", lambda _timeout: _FakeResponseClient())
    monkeypatch.setattr(
        open_web,
        "_load_sqlite_minor_releases",
        lambda _client: [("2025-05-29", "3.50.0"), ("2025-02-06", "3.49.0")],
    )
    query = (
        "As of June 1, 2025, on what dates did the two newest SQLite 3.x minor series first ship? "
        "Give both dates, newest first, and cite SQLite's official release logs."
    )
    results = open_web._search_endoflife_releases(query, time.monotonic() + 10)
    assert [(r["date"], r["url"]) for r in results[:2]] == [
        ("2025-05-29", "https://www.sqlite.org/releaselog/3_50_0.html"),
        ("2025-02-06", "https://www.sqlite.org/releaselog/3_49_0.html"),
    ], results


def test_acl_explicit_year_short_papers_and_prior_edition(monkeypatch) -> None:
    open_web._ACL_VENUES.clear()
    open_web._OFFICIAL_REL_CACHE.clear()
    monkeypatch.setattr(open_web, "_make_client", lambda _timeout: _AclClient())
    try:
        cases = [
            ("ACL 2025 main conference accepted papers", "https://aclanthology.org/2025.acl-long.0.pdf"),
            ("ACL 2026 short papers accepted", "https://aclanthology.org/2026.acl-short.0.pdf"),
            ("ACL main conference accepted papers for the edition before the most recent", "https://aclanthology.org/2025.acl-long.0.pdf"),
        ]
        for query, expected_url in cases:
            results = open_web._search_acl_anthology(query, time.monotonic() + 10)
            assert results, query
            assert results[0]["url"] == expected_url, (query, results)
        pair_query = (
            "How many papers were accepted to the main conference at the most recent ACL, "
            "and how many were accepted at the edition before? Cite both proceedings front matter."
        )
        pair_results = open_web._search_acl_anthology(pair_query, time.monotonic() + 10)
        assert [r["url"] for r in pair_results[:2]] == [
            "https://aclanthology.org/2026.acl-long.0.pdf",
            "https://aclanthology.org/2025.acl-long.0.pdf",
        ], pair_results
    finally:
        open_web._ACL_VENUES.clear()
