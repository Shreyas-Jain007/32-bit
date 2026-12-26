"""Publication, freshness, amendment & suspension date extraction (Lane 2 — Tanmay).

See docs/02-tanmay-safety-dates.md for full specification.
"""

from __future__ import annotations

from contracts import DateInfo


def extract_dates(
    html: str,
    url: str = "",
    max_age_days: int | None = None,
    reference_date: str | None = None,
) -> DateInfo:
    """Extract publication/updated dates and amendment/suspension/future events."""
    raise NotImplementedError("Lane 2 (Tanmay): implement dates.extract_dates")
