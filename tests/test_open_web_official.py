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


def _fake_nobel_person(
    name: str,
    city: str,
    birth_date: str,
    gender: str,
    prizes: list[tuple[str, str, str, str]],
) -> dict:
    return {
        "knownName": {"en": name},
        "gender": gender,
        "birth": {
            "date": birth_date,
            "place": {
                "city": {"en": city},
                "country": {"en": "Testland"},
                "locationString": {"en": f"{city}, Testland"},
            },
        },
        "nobelPrizes": [
            {
                "awardYear": year,
                "category": {"en": category},
                "motivation": {"en": motivation},
                "links": [{"href": facts_url}],
            }
            for year, category, motivation, facts_url in prizes
        ],
    }


def _fake_nobel_org(name: str, prizes: list[tuple[str, str, str, str]]) -> dict:
    return {
        "orgName": {"en": name},
        "nobelPrizes": [
            {
                "awardYear": year,
                "category": {"en": category},
                "motivation": {"en": motivation},
                "links": [{"href": facts_url}],
            }
            for year, category, motivation, facts_url in prizes
        ],
    }


def test_nobel_multi_laureate_chain_returns_all_named_people(monkeypatch) -> None:
    fake = [
        _fake_nobel_person(
            "Ada Inventor", "Alpha", "1900-01-01", "female",
            [("1930", "Chemistry", "for isolating element x", "https://www.nobelprize.org/prizes/chemistry/1930/ada/facts/")],
        ),
        _fake_nobel_person(
            "Bea Inventor", "Beta", "1925-01-01", "female",
            [("1945", "Chemistry", "for synthesis of compounds", "https://www.nobelprize.org/prizes/chemistry/1945/bea/facts/")],
        ),
        _fake_nobel_person(
            "Cyrus Inventor", "Gamma", "1910-01-01", "male",
            [("1945", "Chemistry", "for synthesis of compounds", "https://www.nobelprize.org/prizes/chemistry/1945/cyrus/facts/")],
        ),
    ]
    monkeypatch.setattr(open_web, "_load_nobel_laureates", lambda _deadline: fake)
    query = (
        "Start with the chemist credited with isolating element x, follow her daughter to the "
        "Nobel chemistry award for synthesis of compounds, then identify the daughter's "
        "co-laureate, not her father. Give the mother's and daughter's names and the co-laureate's "
        "birth year."
    )
    results = open_web._search_nobel_prize(query, 1e18)
    urls = [r["url"] for r in results]
    assert len(results) == 3, results
    assert any("/ada/" in u for u in urls)
    assert any("/bea/" in u for u in urls)
    assert any("/cyrus/" in u for u in urls)


def test_nobel_first_award_selects_earliest_prize_and_date(monkeypatch) -> None:
    fake = [
        _fake_nobel_person(
            "Lina Mediator", "Lisbon", "1820-01-01", "female",
            [("1901", "Peace", "for lifelong international mediation", "https://www.nobelprize.org/prizes/peace/1901/lina/facts/")],
        ),
        _fake_nobel_person(
            "Oren Mediator", "Porto", "1825-01-01", "male",
            [("1901", "Peace", "for international mediation and diplomacy", "https://www.nobelprize.org/prizes/peace/1901/oren/facts/")],
        ),
        _fake_nobel_org(
            "Global Relief Committee",
            [
                ("1917", "Peace", "for humanitarian relief during war", "https://www.nobelprize.org/prizes/peace/1917/relief/facts/"),
                ("1963", "Peace", "for work with the city convention", "https://www.nobelprize.org/prizes/peace/1963/relief/facts/"),
            ],
        ),
    ]
    monkeypatch.setattr(open_web, "_load_nobel_laureates", lambda _deadline: fake)
    query = (
        "Identify the Lisbon-born founder of the relief movement who shared the first Nobel Peace "
        "Prize, then the Porto-born individual who shared that award. Give the first Nobel Peace "
        "Prize year for the global Relief Committee itself, not the later joint award."
    )
    results = open_web._search_nobel_prize(query, 1e18)
    urls = [r["url"] for r in results]
    assert any("/lina/" in u for u in urls), results
    assert any("/oren/" in u for u in urls), results
    org_results = [r for r in results if "/relief/" in r["url"]]
    assert [r["url"] for r in org_results] == ["https://www.nobelprize.org/prizes/peace/1917/relief/facts/"], results
    assert org_results[0]["date"] == "1917-10-01"
