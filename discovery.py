"""Candidate discovery, role-aware & anti-SEO trust ranking (Lane 4 — Tanish).

See docs/04-tanish-discovery-server.md for full specification.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from contracts import AccountCreds, DateInfo, FetchedDoc, SearchCandidate


def find_results(
    query: str,
    role: str | None = None,
    freshness: dict[str, Any] | None = None,
    source: dict[str, Any] | None = None,
    account: AccountCreds | None = None,
    fetch_fn: Callable[[str, AccountCreds | None, float], FetchedDoc] | None = None,
    dates_fn: Callable[..., DateInfo] | None = None,
) -> list[SearchCandidate]:
    """Discover and rank up to 10 candidate URLs for the given query/role/freshness."""
    raise NotImplementedError("Lane 4 (Tanish): implement discovery.find_results")
