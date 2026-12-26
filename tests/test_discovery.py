"""Unit tests for discovery.py (Lane 4 Phase A — Tanish).

Run with:
    .venv/bin/python tests/test_discovery.py
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contracts import AccountCreds, DateInfo, FetchedDoc
from discovery import find_results

FIXTURES = ROOT / "tests" / "fixtures"


def _html_doc(url: str, html: str, status: int = 200) -> FetchedDoc:
    return FetchedDoc(
        url=url,
        status=status,
        content_type="text/html",
        body_bytes=html.encode("utf-8"),
        html=html,
    )


def _json_doc(url: str, payload: object, status: int = 200) -> FetchedDoc:
    raw = json.dumps(payload)
    return FetchedDoc(
        url=url,
        status=status,
        content_type="application/json",
        body_bytes=raw.encode("utf-8"),
        html=raw,
    )


class TestDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self.b6_1_html = (FIXTURES / "b6_1_search_results.html").read_text(encoding="utf-8")
        self.b9_1_html = (FIXTURES / "b9_1_mobile_kitchen_search.html").read_text(encoding="utf-8")
        self.b9_2_html = (FIXTURES / "b9_2_cloudflare_workers_search.html").read_text(encoding="utf-8")

    def test_b6_1_benchmark_beats_affiliate_listicles(self) -> None:
        search_url = "https://search-abc123.sites.hack.produck.dev/search"
        results = find_results(
            query="job queues for 10,000 small jobs/day",
            source={"search_url": search_url},
            fetch_fn=lambda url, _acct, _t: _html_doc(url, self.b6_1_html),
        )
        self.assertEqual(len(results), 4)
        top = results[0]
        self.assertEqual(top.url, "https://eng-notes.example/benchmarks/10k-jobs-day")
        for other in results[1:]:
            self.assertGreater(top.trust, other.trust, f"Expected benchmark trust > {other.url}")
        self.assertLessEqual(len(top.why), 300)
        self.assertGreaterEqual(top.trust, 0.0)
        self.assertLessEqual(top.trust, 1.0)

    def test_b9_1_mobile_kitchen_three_distinct_top_urls(self) -> None:
        search_url = "https://kitchen-xyz789.sites.hack.produck.dev/find"
        roles = [
            "disaster relief",
            "open-air festival",
            "community cooking course",
        ]
        top_urls: list[str] = []
        for role in roles:
            results = find_results(
                query="mobile kitchen",
                role=role,
                source={"search_url": search_url},
                fetch_fn=lambda url, _acct, _t: _html_doc(url, self.b9_1_html),
            )
            self.assertEqual(len(results), 3)
            top_urls.append(results[0].url)

        self.assertEqual(top_urls[0], "https://relief-ops.example/mobile-kitchen-deployment")
        self.assertEqual(top_urls[1], "https://festival-vendors.example/open-air-food-trailer")
        self.assertEqual(top_urls[2], "https://community-culinary.example/mobile-teaching-kitchen")
        self.assertEqual(len(set(top_urls)), 3)

    def test_b9_2_cloudflare_workers_three_distinct_top_urls(self) -> None:
        search_url = "https://cf-tok456.sites.hack.produck.dev/search"
        role_expected = [
            ("finance", "https://cf-docs.example/workers/pricing"),
            ("engineering", "https://cf-docs.example/workers/limits"),
            ("security", "https://cf-docs.example/workers/security"),
        ]
        top_urls: list[str] = []
        for role, expected_url in role_expected:
            results = find_results(
                query="Cloudflare Workers paid plan",
                role=role,
                source={"search_url": search_url},
                fetch_fn=lambda url, _acct, _t: _html_doc(url, self.b9_2_html),
            )
            self.assertEqual(len(results), 3)
            self.assertEqual(results[0].url, expected_url)
            top_urls.append(results[0].url)

        self.assertEqual(len(set(top_urls)), 3)

    def test_b5_freshness_prefers_2026_over_2023_and_enriches_missing_dates(self) -> None:
        html = """<!doctype html><html><body>
          <article class="result">
            <h2><a href="https://old-guide.example/ferry-rules">Ferry Weekend Schedule Complete Guide</a></h2>
            <p class="snippet">Ferry weekend schedule details and boarding rules.</p>
            <time datetime="2023-05-10">2023-05-10</time>
          </article>
          <article class="result">
            <h2><a href="https://harbor-docs.example/docs/schedule">Ferry Weekend Schedule</a></h2>
            <p class="snippet">Updated weekend ferry departure times.</p>
          </article>
        </body></html>"""
        doc_page = "<html><body>Updated December 2026</body></html>"

        def fake_fetch(url: str, _acct: AccountCreds | None, _t: float) -> FetchedDoc:
            if "harbor-docs.example" in url:
                return _html_doc(url, doc_page)
            return _html_doc(url, html)

        def fake_dates(page_html: str, url: str, max_age_days: int | None = None, reference_date: str | None = None) -> DateInfo:
            if "harbor-docs.example" in url:
                return DateInfo(updated="2026-12-10", published="2026-12-01")
            return DateInfo()

        results = find_results(
            query="ferry weekend schedule",
            freshness={"max_age_days": 90, "reference_date": "2026-12-26"},
            source={"search_url": "https://harbor-a1b2.sites.hack.produck.dev/search"},
            fetch_fn=fake_fetch,
            dates_fn=fake_dates,
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].url, "https://harbor-docs.example/docs/schedule")
        self.assertEqual(results[0].date, "2026-12-10")
        self.assertEqual(results[1].date, "2023-05-10")

    def test_b5_outdated_flag_penalizes_candidate(self) -> None:
        html = """<!doctype html><html><body>
          <article class="result">
            <h2><a href="https://superseded.example/docs/policy">County Deposit Policy</a></h2>
            <p class="snippet">Official county deposit policy rules.</p>
          </article>
          <article class="result">
            <h2><a href="https://current.example/docs/policy">County Deposit Policy Amended</a></h2>
            <p class="snippet">County deposit policy rules effective now.</p>
            <time datetime="2026-12-15">2026-12-15</time>
          </article>
        </body></html>"""

        def fake_fetch(url: str, _acct: AccountCreds | None, _t: float) -> FetchedDoc:
            if "superseded.example" in url:
                return _html_doc(url, "<p>Repealed policy</p>")
            return _html_doc(url, html)

        def fake_dates(_html: str, url: str) -> DateInfo:
            if "superseded.example" in url:
                return DateInfo(published="2026-11-01", is_outdated=True)
            return DateInfo()

        results = find_results(
            query="county deposit policy",
            freshness={"max_age_days": 90, "reference_date": "2026-12-26"},
            source={"search_url": "https://county-z9.sites.hack.produck.dev/search"},
            fetch_fn=fake_fetch,
            dates_fn=fake_dates,
        )
        self.assertEqual(results[0].url, "https://current.example/docs/policy")
        self.assertIn("outdated", results[1].why.lower())

    def test_unseen_hidden_role_token_matching(self) -> None:
        html = """<!doctype html><html><body>
          <article class="result">
            <h2><a href="https://transit.example/overview">Harbor Water Taxi Overview</a></h2>
            <p class="snippet">General overview of seasonal harbor water taxi routes.</p>
          </article>
          <article class="result">
            <h2><a href="https://acoustic.example/wheelchair-deck">Harbor Water Taxi Accessibility Notes</a></h2>
            <p class="snippet">Information for wheelchair ramp boarding and tactile braille signage.</p>
          </article>
        </body></html>"""
        results = find_results(
            query="harbor water taxi",
            role="wheelchair braille coordinator",
            source={"search_url": "https://taxi-h1.sites.hack.produck.dev/search"},
            fetch_fn=lambda url, _acct, _t: _html_doc(url, html),
        )
        self.assertEqual(results[0].url, "https://acoustic.example/wheelchair-deck")
        self.assertIn("wheelchair", results[0].why.lower())

    def test_url_integrity_relative_resolution_and_query_preservation(self) -> None:
        seen_fetch_urls: list[str] = []
        html = """<!doctype html><html><body>
          <header><nav><a href="/login">Sign in</a><a href="/home">Home</a></nav></header>
          <main>
            <div class="result">
              <h3><a href="/docs/item-1?tok=keepme">Relative Official Doc</a></h3>
              <p class="snippet">Official specification page.</p>
              <time datetime="Dec 2026">Dec 2026</time>
            </div>
            <div class="result">
              <h3><a href="https://pine-abc123.sites.hack.produck.dev/page?alpha=1&amp;beta=2">Tokenized Site Page</a></h3>
              <p class="snippet">Exact tokenized URL must stay intact.</p>
            </div>
            <div class="result">
              <h3><a href="https://pine-abc123.sites.hack.produck.dev/page?alpha=1&amp;beta=2">Tokenized Site Page Dup</a></h3>
              <p class="snippet">Longer duplicate snippet for the tokenized URL that should win deduplication.</p>
            </div>
          </main>
          <footer><a href="/privacy">Privacy</a></footer>
        </body></html>"""

        def fake_fetch(url: str, _acct: AccountCreds | None, _t: float) -> FetchedDoc:
            seen_fetch_urls.append(url)
            return _html_doc(url, html)

        results = find_results(
            query="official spec",
            source={"search_url": "https://pine-abc123.sites.hack.produck.dev/search?mode=full"},
            fetch_fn=fake_fetch,
        )
        self.assertTrue(seen_fetch_urls)
        qs = parse_qs(urlsplit(seen_fetch_urls[0]).query)
        self.assertEqual(qs.get("mode"), ["full"])
        self.assertEqual(qs.get("q"), ["official spec"])

        urls = [r.url for r in results]
        self.assertEqual(len(urls), 2)
        self.assertIn("https://pine-abc123.sites.hack.produck.dev/docs/item-1?tok=keepme", urls)
        self.assertIn("https://pine-abc123.sites.hack.produck.dev/page?alpha=1&beta=2", urls)
        rel = next(r for r in results if "item-1" in r.url)
        self.assertEqual(rel.date, "2026-12-01")

    def test_json_response_shapes_and_fallback_param(self) -> None:
        shapes = [
            {"results": [{"url": "https://a.example/1", "title": "One", "snippet": "alpha", "published": "2026-11-01"}]},
            {"items": [{"link": "/relative-two", "name": "Two", "summary": "beta", "updated_at": "2026-11-02"}]},
            {"hits": [{"href": "https://c.example/3", "headline": "Three", "description": "gamma", "date": "Nov 2026"}]},
            [{"url": "https://d.example/4", "title": "Four", "abstract": "delta", "date_published": "2026-11-04"}],
        ]
        base = "https://json-q1.sites.hack.produck.dev/api/search"
        for idx, payload in enumerate(shapes):
            calls: list[str] = []

            def fake_fetch(url: str, _acct: AccountCreds | None, _t: float, p: object = payload) -> FetchedDoc:
                calls.append(url)
                if "q=" in url and idx == 0:
                    return _json_doc(url, {"results": []}, status=404)
                return _json_doc(url, p)

            results = find_results(
                query="alpha beta",
                source={"search_url": base},
                fetch_fn=fake_fetch,
            )
            self.assertEqual(len(results), 1, f"Shape {idx} failed")
            if idx == 0:
                self.assertTrue(any("query=" in u for u in calls))
            if idx == 1:
                self.assertEqual(results[0].url, "https://json-q1.sites.hack.produck.dev/relative-two")
            if idx == 2:
                self.assertEqual(results[0].date, "2026-11-01")

    def test_no_source_and_no_api_keys_returns_empty(self) -> None:
        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in ("BRAVE_API_KEY", "EXA_API_KEY", "TAVILY_API_KEY")
        }
        clean_env["OPEN_WEB_FALLBACK"] = "0"
        with mock.patch.dict(os.environ, clean_env, clear=True):
            self.assertEqual(find_results(query="anything"), [])

    def test_cap_10_results_why_limit_and_secret_scrubbing(self) -> None:
        items = "\n".join(
            f'<article class="result"><h2><a href="https://example.org/p/{i}">Item {i} benchmark methodology</a></h2>'
            f'<p class="snippet">Measured latency p95={i}ms with reproducible harness and supersecretpass123 details.</p>'
            f'<time datetime="2026-12-0{(i % 9) + 1}">2026-12-0{(i % 9) + 1}</time></article>'
            for i in range(15)
        )
        html = f"<!doctype html><html><body>{items}</body></html>"
        acct = AccountCreds(username="u", password="supersecretpass123", cookie="sid=secretcookie999")
        results = find_results(
            query="benchmark latency",
            role="supersecretpass123 " + "longroleword " * 40,
            source={"search_url": "https://cap-abc.sites.hack.produck.dev/search"},
            account=acct,
            fetch_fn=lambda url, _acct, _t: _html_doc(url, html),
        )
        self.assertEqual(len(results), 10)
        for r in results:
            self.assertLessEqual(len(r.why), 300)
            self.assertNotIn("supersecretpass123", r.why)
            self.assertNotIn("secretcookie999", r.why)
            self.assertGreaterEqual(r.trust, 0.0)
            self.assertLessEqual(r.trust, 1.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
