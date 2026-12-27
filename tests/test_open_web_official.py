"""Unit tests for general official-source lookup resolution in open_web.py."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import open_web


def test_sec_company_matches_possessive_uppercase_ticker() -> None:
    tickers = [
        ("acme widgets", "acme", 1234, "ACME WIDGETS CORP"),
        ("unrelated holdings", "unh", 5678, "UNRELATED HOLDINGS INC"),
    ]
    query = "From ACME's 2023 annual report Consolidated Balance Sheet, give Inventory and Total current assets."
    matched = open_web._match_sec_company(query, tickers)
    assert matched == (1234, "ACME WIDGETS CORP")


def test_pep_lookup_prefers_dedicated_generic_alias_statement(monkeypatch) -> None:
    fake_peps = {
        "100": {
            "number": 100,
            "title": "Type Parameter Syntax",
            "status": "Final",
            "created": "15-Jun-2022",
            "url": "https://peps.example/pep-0100/",
        },
        "101": {
            "number": 101,
            "title": "Deferred Evaluation Of Annotations Using Descriptors",
            "status": "Final",
            "created": "11-Jan-2021",
            "url": "https://peps.example/pep-0101/",
        },
    }
    monkeypatch.setattr(open_web, "_load_peps_index", lambda _deadline: fake_peps)
    query = (
        "Use the accepted Python proposal that adds a dedicated statement for declaring a generic alias, "
        "rather than the earlier annotation-based proposal."
    )
    results = open_web._search_python_peps(query, 1e18)
    assert results and results[0]["url"] == "https://peps.example/pep-0100/"
