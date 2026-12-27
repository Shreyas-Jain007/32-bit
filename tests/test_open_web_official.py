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
