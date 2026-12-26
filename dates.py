"""Publication, freshness, amendment & suspension date extraction (Lane 2 — Tanmay).

See docs/02-tanmay-safety-dates.md for full specification.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from bs4 import BeautifulSoup, Comment, Tag

from contracts import DateEvent, DateEventKind, DateInfo, MAX_SNIPPET_CHARS, WarningItem, clip_text

_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_MONTH_NAMES_RE = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)

# Explicit date patterns requiring either a 4-digit year (19xx-20xx) or month name.
_ISO_DATE_RE = re.compile(r"\b((?:19|20)\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")
_SLASH_YMD_RE = re.compile(r"\b((?:19|20)\d{2})/(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01])\b")
_SLASH_MDY_RE = re.compile(r"\b(0?[1-9]|[12]\d|3[01])/(0?[1-9]|[12]\d|3[01])/((?:19|20)\d{2})\b")
_MONTH_DAY_YEAR_RE = re.compile(
    rf"\b({_MONTH_NAMES_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_DAY_MONTH_YEAR_RE = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_NAMES_RE}),?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)

# Combined scanner for explicit date occurrences in visible prose.
_ANY_EXPLICIT_DATE_RE = re.compile(
    rf"(?P<iso>\b(?:19|20)\d{{2}}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b)"
    rf"|(?P<ymd>\b(?:19|20)\d{{2}}/(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])\b)"
    rf"|(?P<mdy>\b(?:0?[1-9]|[12]\d|3[01])/(?:0?[1-9]|[12]\d|3[01])/(?:19|20)\d{{2}}\b)"
    rf"|(?P<mon_dy>\b{_MONTH_NAMES_RE}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:19|20)\d{{2}}\b)"
    rf"|(?P<d_mon_y>\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_NAMES_RE},?\s+(?:19|20)\d{{2}}\b)",
    re.IGNORECASE,
)

_PUBLISHED_META_KEYS = frozenset({
    "article:published_time",
    "og:article:published_time",
    "datepublished",
    "pubdate",
    "publishdate",
    "publish_date",
    "dc.date.issued",
    "dcterms.issued",
    "dc.date",
    "date",
    "citation_publication_date",
    "sailthru.date",
})
_UPDATED_META_KEYS = frozenset({
    "article:modified_time",
    "og:article:modified_time",
    "og:updated_time",
    "datemodified",
    "last-modified",
    "last_modified",
    "dcterms.modified",
    "dc.date.modified",
    "revised",
})

_TIME_PUB_LABEL_RE = re.compile(r"(?i)\b(?:published|posted|created|date\s*:)\b")
_TIME_UPD_LABEL_RE = re.compile(r"(?i)\b(?:updated|last\s+modified|modified|revised)\b")
_TIME_EVENT_LABEL_RE = re.compile(
    r"(?i)\b(?:amended|amendment|suspended|suspension|repealed|revoked|rescinded|superseded|effective|takes?\s+effect)\b"
)

# Priority-ordered temporal event cues.
_EVENT_CUE_PATTERNS: tuple[tuple[DateEventKind, re.Pattern[str]], ...] = (
    (
        "repealed",
        re.compile(
            r"(?i)\b(?:repealed|revoked|rescinded|superseded|replaced\s+by|no\s+longer\s+in\s+effect|sunsets?)\b"
        ),
    ),
    (
        "suspended",
        re.compile(r"(?i)\b(?:suspended|suspension|paused|on\s+hold\s+until|moratorium)\b"),
    ),
    (
        "amended",
        re.compile(
            r"(?i)\b(?:amended|amendment|modified\s+(?:on|effective|as\s+of|by)|revised\s+(?:on|effective|as\s+of|by))\b"
        ),
    ),
    (
        "effective",
        re.compile(
            r"(?i)\b(?:effective(?:\s+date|\s+on|\s+as\s+of|\s+beginning|\s+starting)?|"
            r"takes?\s+effect|shall\s+take\s+effect|goes?\s+into\s+effect|beginning\s+on|in\s+force)\b"
        ),
    ),
    (
        "updated",
        re.compile(r"(?i)\b(?:last\s+updated|updated(?:\s+on|\s+as\s+of|\s*:)?|last\s+modified|modified\s*:)\b"),
    ),
    (
        "published",
        re.compile(r"(?i)\b(?:published(?:\s+on|\s*:)?|originally\s+published|posted(?:\s+on|\s*:))\b"),
    ),
)

_COMPARISON_PREFIX_RE = re.compile(r"(?i)\b(?:relative\s+to|compared\s+(?:to|with)|as\s+compared\s+to)\s+$")
_RANGE_CONNECTOR_RE = re.compile(r"(?i)^\s*(?:to|through|thru|until|and|[–—-])\s*$")
_UNTIL_PREFIX_RE = re.compile(r"(?i)\b(?:until|through|thru)\s+$")
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\bJan\.)(?<!\bFeb\.)(?<!\bMar\.)(?<!\bApr\.)(?<!\bJun\.)(?<!\bJul\.)"
    r"(?<!\bAug\.)(?<!\bSep\.)(?<!\bSept\.)(?<!\bOct\.)(?<!\bNov\.)(?<!\bDec\.)"
    r"(?<!\bNo\.)(?<!\bv\.)(?<!\bvs\.)(?<!\bDr\.)(?<!\bMr\.)(?<!\bMrs\.)(?<!\bMs\.)"
    r"(?<=[.!?])\s+"
)
_BLOCK_TAGS = ("p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "dd", "dt", "blockquote")
_HAS_MONTH_OR_YEAR_RE = re.compile(rf"(?i)(?:{_MONTH_NAMES_RE}|\b(?:19|20)\d{{2}}\b)")


def _make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def _valid_iso(y: int, m: int, d: int) -> str | None:
    if not (1900 <= y <= 2100):
        return None
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def _normalize_iso_date(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None

    m = _ISO_DATE_RE.search(text)
    if m:
        return _valid_iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    m = _SLASH_YMD_RE.search(text)
    if m:
        return _valid_iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    m = _MONTH_DAY_YEAR_RE.search(text)
    if m:
        mon = _MONTH_MAP.get(m.group(1).rstrip(".").lower())
        if mon:
            return _valid_iso(int(m.group(3)), mon, int(m.group(2)))

    m = _DAY_MONTH_YEAR_RE.search(text)
    if m:
        mon = _MONTH_MAP.get(m.group(2).rstrip(".").lower())
        if mon:
            return _valid_iso(int(m.group(3)), mon, int(m.group(1)))

    m = _SLASH_MDY_RE.search(text)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if a > 12 and b <= 12:
            return _valid_iso(y, b, a)
        return _valid_iso(y, a, b)

    # RFC 2822 / HTTP-date fallback (e.g. Last-Modified header in meta).
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            return _valid_iso(dt.year, dt.month, dt.day)
    except (TypeError, ValueError, IndexError):
        pass

    # Guarded dateparser fallback only when explicit month name or 4-digit year exists.
    if not _HAS_MONTH_OR_YEAR_RE.search(text):
        return None
    try:
        import dateparser  # Lazy import to keep common path fast.

        parsed = dateparser.parse(
            text,
            settings={"STRICT_PARSING": True, "PREFER_DATES_FROM": "past"},
        )
        if parsed is not None:
            return _valid_iso(parsed.year, parsed.month, parsed.day)
    except Exception:
        return None
    return None


def _parse_reference_date(reference_date: str | None) -> date:
    if reference_date:
        norm = _normalize_iso_date(reference_date)
        if norm:
            return date.fromisoformat(norm)
    return datetime.now(timezone.utc).date()


def _walk_jsonld(
    obj: Any,
    published: list[str],
    created: list[str],
    modified: list[str],
    valid_from: list[str],
    expires: list[str],
    depth: int = 0,
) -> None:
    if depth > 8:
        return
    if isinstance(obj, list):
        for item in obj:
            _walk_jsonld(item, published, created, modified, valid_from, expires, depth + 1)
        return
    if not isinstance(obj, dict):
        return

    for key, val in obj.items():
        if key == "@graph":
            _walk_jsonld(val, published, created, modified, valid_from, expires, depth + 1)
            continue
        k_low = key.lower()
        if isinstance(val, str):
            norm = _normalize_iso_date(val)
            if not norm:
                continue
            if k_low == "datepublished":
                published.append(norm)
            elif k_low == "datecreated":
                created.append(norm)
            elif k_low == "datemodified":
                modified.append(norm)
            elif k_low == "validfrom":
                valid_from.append(norm)
            elif k_low == "expires":
                expires.append(norm)
        elif isinstance(val, (dict, list)):
            _walk_jsonld(val, published, created, modified, valid_from, expires, depth + 1)


def _extract_jsonld_dates(soup: BeautifulSoup) -> tuple[str | None, str | None, list[str], list[str]]:
    published: list[str] = []
    created: list[str] = []
    modified: list[str] = []
    valid_from: list[str] = []
    expires: list[str] = []

    for script in soup.find_all("script", attrs={"type": re.compile(r"(?i)ld\+json")}):
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        _walk_jsonld(data, published, created, modified, valid_from, expires)

    pub = published[0] if published else (created[0] if created else None)
    upd = max(modified) if modified else None
    return pub, upd, valid_from, expires


def _extract_meta_dates(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    pub_specific: list[str] = []
    pub_generic: list[str] = []
    upd_list: list[str] = []

    for meta in soup.find_all("meta"):
        content = meta.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        keys: list[str] = []
        for attr in ("property", "name", "http-equiv", "itemprop"):
            val = meta.get(attr)
            if isinstance(val, str) and val.strip():
                keys.append(val.strip().lower())
        if not keys:
            continue
        norm = _normalize_iso_date(content)
        if not norm:
            continue
        for k in keys:
            if k in _UPDATED_META_KEYS:
                upd_list.append(norm)
            elif k in _PUBLISHED_META_KEYS:
                if k == "date":
                    pub_generic.append(norm)
                else:
                    pub_specific.append(norm)

    pub = pub_specific[0] if pub_specific else (pub_generic[0] if pub_generic else None)
    upd = max(upd_list) if upd_list else None
    return pub, upd


_UNTRUSTED_ZONES = frozenset({"review", "quoted"})
_HIDDEN_STYLE_RE = re.compile(
    r"(?i)(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|"
    r"opacity\s*:\s*0(?:\.0+)?(?:\s*;|\s*$|\s*!)|font-size\s*:\s*0(?:\.0+)?(?:px|pt|em|rem|%)?(?:\s*;|\s*$|\s*!))"
)


def _is_hidden_or_untrusted(tag: Tag) -> bool:
    if tag.get("data-trust-zone") in _UNTRUSTED_ZONES:
        return True
    if tag.has_attr("hidden"):
        return True
    aria_hidden = tag.get("aria-hidden")
    if isinstance(aria_hidden, str) and aria_hidden.strip().lower() == "true":
        return True
    style = tag.get("style")
    if isinstance(style, str) and _HIDDEN_STYLE_RE.search(style):
        return True
    return False


def _in_hidden_or_untrusted(tag: Tag) -> bool:
    cur: Tag | None = tag
    while isinstance(cur, Tag):
        if _is_hidden_or_untrusted(cur):
            return True
        cur = cur.parent if isinstance(cur.parent, Tag) else None
    return False


def _extract_time_tag_dates(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    pub: str | None = None
    upd: str | None = None

    for time_tag in soup.find_all("time"):
        if _in_hidden_or_untrusted(time_tag):
            continue
        dt_attr = time_tag.get("datetime")
        raw = dt_attr if isinstance(dt_attr, str) and dt_attr.strip() else time_tag.get_text(" ", strip=True)
        norm = _normalize_iso_date(raw)
        if not norm:
            continue
        parent_text = time_tag.parent.get_text(" ", strip=True) if isinstance(time_tag.parent, Tag) else ""
        # Inspect text preceding the <time> element within the same block/line.
        idx = parent_text.find(time_tag.get_text(" ", strip=True))
        prefix = parent_text[max(0, idx - 60): idx] if idx >= 0 else parent_text[:60]

        if _TIME_UPD_LABEL_RE.search(prefix) and not _TIME_EVENT_LABEL_RE.search(prefix):
            if upd is None or norm > upd:
                upd = norm
        elif _TIME_PUB_LABEL_RE.search(prefix) and not _TIME_EVENT_LABEL_RE.search(prefix):
            if pub is None:
                pub = norm

    return pub, upd


def _fallback_htmldate(html: str, url: str, *, original: bool) -> str | None:
    if not html or not _HAS_MONTH_OR_YEAR_RE.search(html):
        return None
    try:
        import htmldate  # Lazy import.

        found = htmldate.find_date(
            html,
            url=url or None,
            original_date=original,
            outputformat="%Y-%m-%d",
        )
        return _normalize_iso_date(found)
    except Exception:
        return None


_BLOCK_TAG_SET = frozenset(_BLOCK_TAGS + ("div",))


def _extract_sentences(soup: BeautifulSoup) -> list[str]:
    # Mutate parsed soup directly (eliminates expensive serialize + re-parse clone).
    for tag in soup.find_all(("script", "style", "noscript", "template")):
        tag.decompose()
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for tag in list(soup.find_all(True)):
        if tag.parent is not None and _is_hidden_or_untrusted(tag):
            tag.decompose()

    root = soup.body if soup.body is not None else soup
    sentences: list[str] = []
    seen_blocks: set[str] = set()

    for block in root.find_all(_BLOCK_TAG_SET):
        # O(children) leaf-block check instead of O(subtree) block.find(...).
        if any(isinstance(c, Tag) and c.name in _BLOCK_TAG_SET for c in block.children):
            continue
        text = " ".join(block.get_text(" ", strip=True).split())
        if not text or text in seen_blocks:
            continue
        seen_blocks.add(text)
        for sent in _SENTENCE_SPLIT_RE.split(text):
            cleaned = sent.strip()
            if cleaned:
                sentences.append(cleaned)

    if not sentences:
        raw_text = " ".join(root.get_text(" ", strip=True).split())
        if raw_text:
            sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(raw_text) if s.strip()]
    return sentences


def _classify_cue(context: str) -> DateEventKind | None:
    for kind, pattern in _EVENT_CUE_PATTERNS:
        if pattern.search(context):
            return kind
    return None


def _best_snippet(existing: str, candidate: str) -> str:
    clipped = clip_text(candidate, MAX_SNIPPET_CHARS)
    if not existing:
        return clipped
    if existing.startswith("Metadata ") and not clipped.startswith("Metadata "):
        return clipped
    if existing.startswith("JSON-LD ") and not clipped.startswith("JSON-LD "):
        return clipped
    # Prefer the richer descriptive sentence over a bare heading.
    if len(clipped) > len(existing) and (len(existing) < 40 or "." in clipped):
        return clipped
    return existing


def extract_dates(
    html: str,
    url: str = "",
    max_age_days: int | None = None,
    reference_date: str | None = None,
) -> DateInfo:
    """Extract publication/updated dates and amendment/suspension/future events."""
    if not html or not isinstance(html, str) or not html.strip():
        return DateInfo()

    ref = _parse_reference_date(reference_date)
    soup = _make_soup(html)

    # 1. Structured metadata (JSON-LD > meta > labeled <time>).
    ld_pub, ld_upd, ld_valid_from, ld_expires = _extract_jsonld_dates(soup)
    meta_pub, meta_upd = _extract_meta_dates(soup)
    time_pub, time_upd = _extract_time_tag_dates(soup)

    published = ld_pub or meta_pub or time_pub
    updated = ld_upd or meta_upd or time_upd

    # 2. htmldate fallback only when structured metadata missed published/updated (skip huge DOMs >200KB).
    if len(html) <= 200_000:
        if published is None:
            published = _fallback_htmldate(html, url, original=True)
        if updated is None:
            fallback_upd = _fallback_htmldate(html, url, original=False)
            # Avoid echoing the publication date as a separate updated date.
            if fallback_upd and (published is None or fallback_upd > published):
                updated = fallback_upd

    # 3. Temporal event scanning over visible sentences (H-FV-01).
    events_map: dict[tuple[str, DateEventKind], str] = {}
    effective_set: set[str] = set()
    suspension_ranges: list[tuple[date, date | None, str, bool]] = []

    def record_event(iso_date: str, kind: DateEventKind, snippet: str) -> None:
        key = (iso_date, kind)
        events_map[key] = _best_snippet(events_map.get(key, ""), snippet)
        if kind in ("effective", "future"):
            effective_set.add(iso_date)

    # Include structured JSON-LD validFrom / expires events.
    for vf in ld_valid_from:
        vf_d = date.fromisoformat(vf)
        kind: DateEventKind = "future" if vf_d > ref else "effective"
        record_event(vf, kind, f"JSON-LD validFrom: {vf}")
    for exp in ld_expires:
        exp_d = date.fromisoformat(exp)
        kind = "repealed" if exp_d <= ref else "effective"
        record_event(exp, kind, f"JSON-LD expires: {exp}")

    for sentence in _extract_sentences(soup):
        matches = list(_ANY_EXPLICIT_DATE_RE.finditer(sentence))
        if not matches:
            continue
        prev_end = 0
        prev_kind: DateEventKind | None = None
        sent_suspended_dates: list[tuple[date, bool]] = []

        for match in matches:
            raw = match.group(0)
            iso = _normalize_iso_date(raw)
            if not iso:
                prev_end = match.end()
                continue

            prefix = sentence[prev_end: match.start()]
            # Skip comparison anchors like "(future effective date relative to 2026-12-15)".
            if _COMPARISON_PREFIX_RE.search(prefix):
                prev_end = match.end()
                continue

            d_obj = date.fromisoformat(iso)
            kind = _classify_cue(prefix)
            is_range_end = False
            if kind is None and prev_kind is not None and _RANGE_CONNECTOR_RE.match(prefix):
                # Continuation of a date range (e.g. "suspended from 2026-11-01 to 2026-12-31").
                kind = "suspended" if prev_kind == "suspended" else prev_kind
                is_range_end = True
            elif kind is None and prev_kind is None:
                # Try broader sentence prefix if no earlier match existed.
                kind = _classify_cue(sentence[: match.start()])

            if kind is not None:
                event_kind: DateEventKind = kind
                if kind == "effective" and d_obj > ref:
                    event_kind = "future"
                record_event(iso, event_kind, sentence)

                if kind == "suspended":
                    until_only = bool(_UNTIL_PREFIX_RE.search(prefix)) and not is_range_end
                    sent_suspended_dates.append((d_obj, until_only))

                prev_kind = kind

            prev_end = match.end()

        if sent_suspended_dates:
            if len(sent_suspended_dates) >= 2:
                start_d = sent_suspended_dates[0][0]
                end_d = sent_suspended_dates[-1][0]
                if start_d > end_d:
                    start_d, end_d = end_d, start_d
                suspension_ranges.append((start_d, end_d, sentence, False))
            else:
                only_d, until_only = sent_suspended_dates[0]
                suspension_ranges.append((only_d, None, sentence, until_only))

    # Ensure structured published/updated dates appear in events if absent from prose.
    if published and (published, "published") not in events_map:
        record_event(published, "published", f"Metadata published date: {published}")
    if updated and (updated, "updated") not in events_map:
        record_event(updated, "updated", f"Metadata updated date: {updated}")

    events = [
        DateEvent(date=d, kind=k, snippet=snip)
        for (d, k), snip in sorted(events_map.items(), key=lambda item: (item[0][0], item[0][1]))
    ]
    effective_dates = sorted(effective_set)

    # 4. Freshness evaluation & warnings.
    warnings: list[WarningItem] = []
    seen_warnings: set[tuple[str, str]] = set()
    is_outdated = False

    def add_warn(code: str, detail: str) -> None:
        item = WarningItem(code=code, detail=detail)  # type: ignore[arg-type]
        key = (item.code, item.detail)
        if key not in seen_warnings:
            seen_warnings.add(key)
            warnings.append(item)

    known_dates = [d for d in (updated, published) if d]
    best_date = max(known_dates) if known_dates else None

    if max_age_days is not None and best_date is not None:
        age_days = (ref - date.fromisoformat(best_date)).days
        if age_days > max_age_days:
            is_outdated = True
            add_warn(
                "outdated",
                f"Page date {best_date} is older than max_age_days={max_age_days} ({age_days} days old).",
            )

    for ev in events:
        if ev.kind == "repealed" and date.fromisoformat(ev.date) <= ref:
            is_outdated = True
            add_warn(
                "outdated",
                f"Document notes repeal/supersession on {ev.date}: {ev.snippet[:180]}",
            )

    seen_suspension_snippets: set[str] = set()
    for start_d, end_d, snip, until_only in suspension_ranges:
        is_active = False
        if end_d is not None:
            is_active = start_d <= ref <= end_d
            label = f"{start_d.isoformat()} to {end_d.isoformat()}"
        elif until_only:
            is_active = ref <= start_d
            label = f"until {start_d.isoformat()}"
        else:
            is_active = start_d <= ref
            label = start_d.isoformat()

        if is_active and snip not in seen_suspension_snippets:
            seen_suspension_snippets.add(snip)
            add_warn(
                "other",
                f"Policy notes active suspension ({label}): {clip_text(snip, 180)}",
            )

    return DateInfo(
        published=published,
        updated=updated,
        effective_dates=effective_dates,
        events=events,
        is_outdated=is_outdated,
        warnings=warnings,
    )


_PDF_META_DATE_RE = re.compile(
    r"(?:D:)?((?:19|20)\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])"
)
_MONTH_DAY_RANGE_RE = re.compile(
    rf"\b(?P<m1>{_MONTH_NAMES_RE})\s+(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s*(?:[–—-]|to)\s*"
    rf"(?:(?:{_MONTH_NAMES_RE})\s+)?\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?P<y>(?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_DAY_MONTH_RANGE_RE = re.compile(
    rf"\b(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s*(?:(?P<m1>{_MONTH_NAMES_RE})\s*)?(?:[–—-]|to)\s*"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?P<m2>{_MONTH_NAMES_RE}),?\s+(?P<y>(?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_MONTH_YEAR_RE = re.compile(
    rf"\b(?P<m>{_MONTH_NAMES_RE})\s+(?P<y>(?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)


def _parse_pdf_meta_date(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    m = _PDF_META_DATE_RE.search(raw.strip())
    if not m:
        return None
    return _valid_iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def extract_pdf_dates(
    body_bytes: bytes,
    url: str = "",
    max_pages: int = 3,
) -> DateInfo:
    """Extract publication/conference date and metadata dates from a binary PDF."""
    if not body_bytes:
        return DateInfo()
    try:
        import pymupdf
    except Exception:
        return DateInfo()

    meta_pub: str | None = None
    meta_upd: str | None = None
    front_text_parts: list[str] = []
    try:
        pdf = pymupdf.open(stream=body_bytes, filetype="pdf")
    except Exception:
        return DateInfo()
    try:
        if pdf.is_encrypted and not pdf.authenticate(""):
            return DateInfo()
        meta = pdf.metadata or {}
        meta_pub = _parse_pdf_meta_date(meta.get("creationDate"))
        meta_upd = _parse_pdf_meta_date(meta.get("modDate"))
        for idx in range(min(len(pdf), max_pages)):
            txt = pdf[idx].get_text("text") or ""
            if txt.strip():
                front_text_parts.append(txt)
    finally:
        pdf.close()

    front_text = "\n".join(front_text_parts)
    text_date: str | None = None
    text_snippet = ""

    # Prefer explicit front-matter conference/publication date ranges (e.g. "July 2–7, 2026").
    for pat in (_MONTH_DAY_RANGE_RE, _DAY_MONTH_RANGE_RE):
        m = pat.search(front_text)
        if not m:
            continue
        gd = m.groupdict()
        mon_name = (gd.get("m1") or gd.get("m2") or "").rstrip(".").lower()
        mon = _MONTH_MAP.get(mon_name)
        if mon:
            iso = _valid_iso(int(gd["y"]), mon, int(gd["d1"]))
            if iso:
                text_date = iso
                text_snippet = clip_text(" ".join(m.group(0).split()), MAX_SNIPPET_CHARS)
                break

    # Next try single explicit dates on pages 1-3.
    if text_date is None and front_text:
        for m in _ANY_EXPLICIT_DATE_RE.finditer(front_text):
            iso = _normalize_iso_date(m.group(0))
            if iso:
                text_date = iso
                start = max(0, m.start() - 40)
                end = min(len(front_text), m.end() + 40)
                text_snippet = clip_text(" ".join(front_text[start:end].split()), MAX_SNIPPET_CHARS)
                break

    # Finally fall back to "Month YYYY" in front matter (e.g. "July 2026").
    if text_date is None and front_text:
        m = _MONTH_YEAR_RE.search(front_text)
        if m:
            mon = _MONTH_MAP.get(m.group("m").rstrip(".").lower())
            if mon:
                iso = _valid_iso(int(m.group("y")), mon, 1)
                if iso:
                    text_date = iso
                    text_snippet = clip_text(" ".join(m.group(0).split()), MAX_SNIPPET_CHARS)

    published = text_date or meta_pub
    updated = meta_upd if (meta_upd and (published is None or meta_upd > published)) else None
    events: list[DateEvent] = []
    if published:
        events.append(
            DateEvent(
                date=published,
                kind="published",
                snippet=text_snippet or f"PDF published/created date: {published}",
            )
        )
    if updated and updated != published:
        events.append(
            DateEvent(
                date=updated,
                kind="updated",
                snippet=f"PDF metadata modified date: {updated}",
            )
        )

    return DateInfo(
        published=published,
        updated=updated,
        events=events,
    )
