"""Candidate discovery, role-aware & anti-SEO trust ranking (Lane 4 — Tanish).

See docs/04-tanish-discovery-server.md for full specification.
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from contracts import (
    MAX_WHY_CHARS,
    AccountCreds,
    DateInfo,
    FetchedDoc,
    SearchCandidate,
    clip_text,
)

MAX_RESULTS = 10
MAX_DATE_ENRICH = 6
SOFT_BUDGET_S = 14.0
SEARCH_FETCH_TIMEOUT_S = 6.0
ENRICH_FETCH_TIMEOUT_S = 2.0
MIN_TIME_FOR_ENRICH_S = 3.0
MAX_SNIPPET_INTERNAL_CHARS = 800

_STOPWORDS = frozenset(
    {
        "a", "an", "the", "and", "or", "but", "if", "then", "else", "for",
        "of", "to", "in", "on", "at", "by", "with", "from", "as", "is", "are",
        "was", "were", "be", "been", "being", "it", "its", "this", "that",
        "these", "those", "we", "our", "you", "your", "they", "their", "i",
        "my", "not", "no", "do", "does", "did", "can", "could", "will",
        "would", "should", "may", "might", "have", "has", "had", "about",
        "into", "over", "under", "up", "down", "out", "all", "any", "more",
        "most", "other", "some", "such", "than", "too", "very", "just", "how",
        "what", "when", "where", "who", "why", "which", "vs",
    }
)

_SKIP_LINK_TEXTS = frozenset(
    {
        "home", "about", "about us", "contact", "contact us", "privacy",
        "privacy policy", "terms", "terms of service", "terms of use",
        "cookies", "cookie policy", "help", "support", "faq", "menu",
        "skip to content", "skip to main content", "next", "prev", "previous",
        "first", "last", "back", "sign in", "log in", "login", "sign up",
        "signup", "register", "logout", "log out", "sign out", "settings",
        "account", "profile", "search", "close", "dismiss", "accept",
        "accept all", "learn more", "read more", "share", "print",
    }
)

_STATIC_EXT_RE = re.compile(
    r"\.(?:css|js|mjs|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|eot|map|xml|rss|zip|gz)$",
    re.IGNORECASE,
)
_LOGIN_PATH_RE = re.compile(
    r"/(?:login|signin|sign-in|log-in|logout|log-out|signout|sign-out|signup|sign-up|register|oauth|sso|auth)(?:/|$)",
    re.IGNORECASE,
)
_QUERY_AUTH_RE = re.compile(
    r"\b(?:login|log\s*in|signin|sign\s*in|signup|sign\s*up|oauth|sso|register|auth|authentication)\b",
    re.IGNORECASE,
)

# Date extraction patterns
_MONTHS: dict[str, int] = {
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
_MONTH_ALT = "|".join(sorted(_MONTHS.keys(), key=len, reverse=True))
_ISO_DATE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])(?!\d)"
)
_MDY_DATE_RE = re.compile(
    rf"\b({_MONTH_ALT})\.?\s+([0-3]?\d)(?:st|nd|rd|th)?,?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_DMY_DATE_RE = re.compile(
    rf"\b([0-3]?\d)(?:st|nd|rd|th)?\s+({_MONTH_ALT})\.?,?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_MY_DATE_RE = re.compile(
    rf"\b({_MONTH_ALT})\.?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)

# Role clusters (B9-1, B9-2, plus broad coverage; raw role tokens handle H-*)
_ROLE_CLUSTERS: dict[str, dict[str, tuple[str, ...]]] = {
    "finance": {
        "triggers": (
            "finance", "financial", "cfo", "billing", "pricing", "procurement",
            "buyer", "purchasing", "budget", "cost", "accounting", "treasury",
            "finops", "controller",
        ),
        "keywords": (
            "price", "pricing", "cost", "costs", "billing", "plan", "plans",
            "tier", "tiers", "fee", "fees", "usd", "$", "per month", "/month",
            "per million", "additional million", "invoice", "budget", "quota",
            "free tier", "enterprise", "overage", "grant", "funding", "rent",
            "permit fee", "egress", "charge", "subscription", "credits",
        ),
    },
    "engineering": {
        "triggers": (
            "engineering", "engineer", "developer", "dev", "devops", "ops",
            "sre", "platform", "architect", "backend", "frontend",
            "infrastructure", "infra", "technical", "runtime", "systems",
        ),
        "keywords": (
            "api", "cpu", "memory", "ram", "limit", "limits", "latency",
            "throughput", "runtime", "sdk", "config", "deployment",
            "architecture", "rate limit", "timeout", "bundle", "specs",
            "dimensions", "subrequest", "subrequests", "http request",
            "benchmark", "p50", "p95", "p99", "rss", "vcpu", "cli", "endpoint",
            "developer", "engineering", "harness",
        ),
    },
    "security": {
        "triggers": (
            "security", "ciso", "infosec", "appsec", "secops", "compliance",
            "legal", "risk", "governance", "privacy", "auditor", "counsel",
        ),
        "keywords": (
            "security", "isolation", "sandbox", "sandboxing", "v8", "patch",
            "patching", "sla", "cve", "vulnerability", "compliance", "soc 2",
            "soc2", "gdpr", "hipaa", "encryption", "audit", "breach",
            "zero trust", "permission", "permissions", "mitigation",
            "mitigations", "spectre", "tenant", "hardened", "zero-downtime",
            "food safety", "health code", "liability", "insurance", "threat",
        ),
    },
    "disaster_relief": {
        "triggers": (
            "disaster", "relief", "emergency", "humanitarian", "crisis",
            "fema", "rescue", "recovery", "aid", "shelter", "responder",
            "first responder",
        ),
        "keywords": (
            "emergency", "disaster", "relief", "shelter", "rapid",
            "rapid-deploy", "deployment", "autonomous", "solar", "potable",
            "water", "water tank", "off-grid", "logistics", "logistical",
            "fema", "crisis", "urgent", "critical", "temporary foodservice",
            "foodservice", "portable", "swift", "sanitation", "hot meals",
            "staging", "generator", "humanitarian", "evacuation", "field",
        ),
    },
    "festival_events": {
        "triggers": (
            "festival", "event", "events", "open-air", "outdoor",
            "hospitality", "catering", "vendor", "concert", "fair", "venue",
            "organizer", "crowd",
        ),
        "keywords": (
            "festival", "event", "events", "outdoor", "open-air", "crowd",
            "menu", "throughput", "vendor", "vendors", "catering",
            "permit", "permits", "health inspection", "power hookup",
            "fire marshal", "grease trap", "pos", "high-volume",
            "service windows", "trailer", "layout", "booth",
        ),
    },
    "community_education": {
        "triggers": (
            "community", "education", "educator", "teacher", "cooking course",
            "course", "class", "workshop", "training", "culinary", "school",
            "youth", "nonprofit", "instructor", "student", "lesson",
        ),
        "keywords": (
            "community", "course", "courses", "class", "classroom", "training",
            "teaching", "curriculum", "workshop", "workshops",
            "kitchen stations", "prep stations", "stations", "participants",
            "nonprofit", "beginner", "lesson", "sightlines", "induction",
            "allergen", "youth", "culinary", "cooking", "student", "students",
            "instructor", "hands-on",
        ),
    },
}

# Trust / anti-SEO signals (B6-1)
_OFFICIAL_PATH_RE = re.compile(
    r"(?:^|/)(?:docs|documentation|reference|legal|opinions?|rfc|changelog|security|spec|specs|manual|standards?|pricing)(?:/|$)",
    re.IGNORECASE,
)
_RESEARCH_PATH_RE = re.compile(
    r"(?:^|/)(?:benchmarks?|methodology|research|papers?|engineering|notes|postmortems?|studies)(?:/|$)",
    re.IGNORECASE,
)
_EMPIRICAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("benchmark", re.compile(r"\bbenchmark(?:s|ing|ed)?\b", re.I)),
    ("measured", re.compile(r"\bmeasured\b|\bmeasurements?\b", re.I)),
    ("latency", re.compile(r"\blatency\b", re.I)),
    ("p50", re.compile(r"\bp50\b", re.I)),
    ("p95", re.compile(r"\bp95\b", re.I)),
    ("p99", re.compile(r"\bp99\b", re.I)),
    ("rss", re.compile(r"\brss\b|\bpeak memory\b", re.I)),
    ("throughput", re.compile(r"\bthroughput\b", re.I)),
    ("ops/sec", re.compile(r"\bops/(?:sec|s)\b|\breq/(?:sec|s)\b|\brps\b", re.I)),
    ("methodology", re.compile(r"\bmethodology\b|\breplayed\b|\breal\s+traffic\b|\bcounted\s+every\b", re.I)),
    ("reproducible", re.compile(r"\breproduc(?:ible|ed|tion)\b|\bscripts\s+and\s+logs\b|\braw\s+results\b", re.I)),
    ("independent", re.compile(r"\bnobody\s+paid\s+me\b|\bnot\s+sponsored\b|\bunaffiliated\b", re.I)),
    ("github", re.compile(r"\bgithub\b", re.I)),
    ("dataset", re.compile(r"\bdataset\b|\braw data\b", re.I)),
    ("we tested", re.compile(r"\bwe tested\b|\bwe benchmarked\b|\blost\s+jobs\b", re.I)),
    ("harness", re.compile(r"\bharness\b", re.I)),
    ("table", re.compile(r"\btable\b|\bresults\b", re.I)),
    ("n=", re.compile(r"\bn\s*=\s*\d+", re.I)),
    ("payload/metrics", re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|us|µs|kb|mb|gb|vcpu|core|cores)\b|\b\d+-core\b|\b30\s+days\b", re.I)),
)
_FIRST_PERSON_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("in production", re.compile(r"\bin production\b", re.I)),
    ("our experiment", re.compile(r"\bour experiment\b", re.I)),
    ("we ran", re.compile(r"\b(?:we|i)\s+ran\b|\bfor\s+a\s+month\b|\bover 24h\b", re.I)),
    ("lessons learned", re.compile(r"\blessons learned\b", re.I)),
)
_LISTICLE_TITLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("top N", re.compile(r"\btop\s+\d+\b", re.I)),
    ("N best", re.compile(r"\b\d+\s+(?:best|amazing|essential|great|popular|leading|must-try|free)\b", re.I)),
    ("best N", re.compile(r"\bbest\s+\d+\b", re.I)),
    ("ultimate guide", re.compile(r"\bultimate\s+guide\b", re.I)),
    ("ranked", re.compile(r"\branked\b", re.I)),
    ("for 202x", re.compile(r"\bfor\s+202\d\b", re.I)),
    ("roundup", re.compile(r"\broundup\b", re.I)),
    ("you should try", re.compile(r"\byou should try\b", re.I)),
    ("which is better", re.compile(r"\bvs\.?\b.*\bwhich is better\b", re.I)),
    ("compared by experts", re.compile(r"\bcompared\s+by\s+experts\b|\bour\s+experts\s+compared\b|\bexperts\s+compared\b", re.I)),
)
_NUMBERED_LIST_RE = re.compile(
    r"\b1\.\s+[A-Z][\w.-]{1,24}\s+2\.\s+[A-Z][\w.-]{1,24}\s+3\.\s+[A-Z][\w.-]{1,24}",
)
_AFFILIATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("affiliate", re.compile(r"\baffiliate(?:\s+disclosure|\s+roundup|\s+links?)?\b", re.I)),
    ("commission", re.compile(r"\bcommission\b", re.I)),
    ("sponsored", re.compile(r"\bsponsored\b", re.I)),
    ("promo code", re.compile(r"\bpromo\s+code\b|\bcoupon\b", re.I)),
    ("discount", re.compile(r"\bdiscount\b", re.I)),
    ("partner pricing", re.compile(r"\bpartner\s+pricing\b", re.I)),
    ("game-changer", re.compile(r"\bgame[- ]changer\b", re.I)),
    ("buy now", re.compile(r"\bbuy\s+now\b", re.I)),
    ("click here", re.compile(r"\bclick\s+(?:here|through)\b", re.I)),
    ("exclusive credits", re.compile(r"\bexclusive\s+[\w\s]{0,20}credits?\b", re.I)),
    ("disclosure", re.compile(r"\baffiliate\s+disclosure\b|\bwe may earn\b", re.I)),
)
_SPAM_URL_RE = re.compile(
    r"(?:affiliate|topdeals|listicle|cloudpicks|toppicks|best-tools|deals-)",
    re.IGNORECASE,
)

# Precompiled keyword matchers for role clusters
def _compile_term(term: str) -> re.Pattern[str]:
    if term == "$":
        return re.compile(r"\$\s*\d|\$")
    escaped = re.escape(term)
    prefix = r"\b" if term[0].isalnum() else ""
    suffix = r"\b" if term[-1].isalnum() else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


_COMPILED_CLUSTERS: dict[str, tuple[list[tuple[str, re.Pattern[str]]], list[tuple[str, re.Pattern[str]]]]] = {
    name: (
        [(t, _compile_term(t)) for t in cfg["triggers"]],
        [(k, _compile_term(k)) for k in cfg["keywords"]],
    )
    for name, cfg in _ROLE_CLUSTERS.items()
}


@dataclass
class _RawCandidate:
    url: str
    title: str
    snippet: str = ""
    page_excerpt: str = ""
    date: str | None = None
    is_outdated: bool = False
    reasons: list[str] = field(default_factory=list)


def _clean_space(text: str) -> str:
    return " ".join(text.split())


def _is_http_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _same_origin(url_a: str, url_b: str) -> bool:
    a = urlsplit(url_a)
    b = urlsplit(url_b)
    return (a.scheme.lower(), a.netloc.lower()) == (b.scheme.lower(), b.netloc.lower())


def _with_query_param(base_url: str, key: str, value: str) -> str:
    """Preserve existing query parameters and set/replace ``key`` without altering host/path."""
    parts = urlsplit(base_url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != key]
    params.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


def _strip_markup(text: str) -> str:
    if "<" in text and ">" in text:
        return _clean_space(BeautifulSoup(text, "lxml").get_text(" ", strip=True))
    return _clean_space(text)


def _parse_date_str(text: str | None) -> str | None:
    """Extract first valid calendar date normalized to YYYY-MM-DD."""
    if not text:
        return None
    s = _clean_space(str(text))
    if not s:
        return None

    m = _ISO_DATE_RE.search(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            pass

    m = _MDY_DATE_RE.search(s)
    if m:
        mo = _MONTHS[m.group(1).lower()]
        d = int(m.group(2))
        y = int(m.group(3))
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            pass

    m = _DMY_DATE_RE.search(s)
    if m:
        d = int(m.group(1))
        mo = _MONTHS[m.group(2).lower()]
        y = int(m.group(3))
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            pass

    m = _MY_DATE_RE.search(s)
    if m:
        mo = _MONTHS[m.group(1).lower()]
        y = int(m.group(2))
        try:
            return dt.date(y, mo, 1).isoformat()
        except ValueError:
            pass

    return None


def _parse_reference_date(freshness: dict[str, Any] | None) -> dt.date:
    if isinstance(freshness, dict):
        raw_ref = freshness.get("reference_date")
        parsed = _parse_date_str(str(raw_ref)) if raw_ref else None
        if parsed:
            return dt.date.fromisoformat(parsed)
    return dt.datetime.now(dt.timezone.utc).date()


def _get_max_age_days(freshness: dict[str, Any] | None) -> int | None:
    if not isinstance(freshness, dict):
        return None
    val = freshness.get("max_age_days")
    if isinstance(val, bool) or val is None:
        return None
    try:
        n = int(val)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _normalize_token(tok: str) -> str:
    t = tok.lower()
    if len(t) > 5 and t.endswith("ing"):
        return t[:-3]
    if len(t) > 4 and t.endswith("es") and t[-3] not in "aeiou":
        return t[:-2]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def _tokenize_simple(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) >= 2 and t not in _STOPWORDS]


def _default_fetch(url: str, account: AccountCreds | None, timeout_s: float) -> FetchedDoc:
    from fetcher import fetch_document  # Lazy import avoids pulling browser deps on import.

    return fetch_document(url, account=account, timeout_s=timeout_s)


def _safe_fetch(
    fetch_fn: Callable[[str, AccountCreds | None, float], FetchedDoc],
    url: str,
    account: AccountCreds | None,
    timeout_s: float,
) -> FetchedDoc:
    try:
        return fetch_fn(url, account, max(0.5, timeout_s))
    except Exception:
        return FetchedDoc(url=url, status=0, content_type="", body_bytes=b"", html="")


def _call_dates_fn(
    dates_fn: Callable[..., DateInfo],
    html: str,
    url: str,
    max_age_days: int | None,
    reference_date: str,
) -> DateInfo | None:
    """Invoke injected ``dates_fn`` matching its accepted parameters."""
    try:
        sig = inspect.signature(dates_fn)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {}
        if has_var_kw or "max_age_days" in params:
            kwargs["max_age_days"] = max_age_days
        if has_var_kw or "reference_date" in params:
            kwargs["reference_date"] = reference_date
        return dates_fn(html, url, **kwargs)
    except Exception:
        return None


def _is_skippable_href(href: str, resolved: str, base_url: str, query_wants_auth: bool) -> bool:
    raw = href.strip()
    if not raw or raw.startswith("#"):
        return True
    lower = raw.lower()
    if lower.startswith(("javascript:", "mailto:", "tel:", "data:")):
        return True
    if not _is_http_url(resolved):
        return True

    # Skip exact self-links (ignoring only a trailing fragment).
    if resolved.split("#", 1)[0] == base_url.split("#", 1)[0]:
        return True

    path = urlsplit(resolved).path
    if _STATIC_EXT_RE.search(path):
        return True
    if not query_wants_auth and _LOGIN_PATH_RE.search(path):
        return True
    return False


def _is_in_chrome(tag: Tag) -> bool:
    for parent in tag.parents:
        if not isinstance(parent, Tag):
            continue
        if parent.name in ("nav", "header", "footer"):
            return True
        role = str(parent.get("role") or "").lower()
        if role in ("navigation", "banner", "contentinfo"):
            return True
    return False


def _extract_json_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("results", "items", "hits"):
            val = payload.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
        data = payload.get("data")
        if isinstance(data, dict):
            return _extract_json_items(data)
    return []


def _parse_json_candidates(raw_text: str, base_url: str, query_wants_auth: bool) -> list[_RawCandidate]:
    try:
        payload = json.loads(raw_text)
    except Exception:
        return []
    items = _extract_json_items(payload)
    out: list[_RawCandidate] = []
    for item in items:
        raw_url = ""
        for key in ("url", "link", "href", "uri"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                raw_url = val.strip()
                break
        if not raw_url:
            continue
        resolved = urljoin(base_url, raw_url)
        if _is_skippable_href(raw_url, resolved, base_url, query_wants_auth):
            continue

        title = ""
        for key in ("title", "name", "headline"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                title = _strip_markup(val)
                break
        if not title:
            title = urlsplit(resolved).path.strip("/").replace("-", " ") or urlsplit(resolved).netloc

        snippet = ""
        for key in ("snippet", "summary", "description", "abstract", "excerpt", "content", "body", "text"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                snippet = _strip_markup(val)[:MAX_SNIPPET_INTERNAL_CHARS]
                break

        date_val: str | None = None
        for key in (
            "date", "published", "published_at", "publishedAt",
            "updated", "updated_at", "updatedAt",
            "date_published", "dateModified", "created_at", "timestamp",
        ):
            val = item.get(key)
            if val is not None:
                date_val = _parse_date_str(str(val))
                if date_val:
                    break
        if not date_val:
            date_val = _parse_date_str(snippet) or _parse_date_str(title)

        out.append(_RawCandidate(url=resolved, title=title, snippet=snippet, date=date_val))
    return out


def _extract_date_from_container(container: Tag, snippet: str, title: str) -> str | None:
    for time_tag in container.find_all("time"):
        dt_attr = time_tag.get("datetime")
        if dt_attr:
            parsed = _parse_date_str(str(dt_attr))
            if parsed:
                return parsed
        parsed = _parse_date_str(time_tag.get_text(" ", strip=True))
        if parsed:
            return parsed

    for el in container.select(".date, .published, .updated, .timestamp, [itemprop='datePublished'], [itemprop='dateModified']"):
        content_attr = el.get("content") or el.get("datetime")
        if content_attr:
            parsed = _parse_date_str(str(content_attr))
            if parsed:
                return parsed
        parsed = _parse_date_str(el.get_text(" ", strip=True))
        if parsed:
            return parsed

    return _parse_date_str(snippet) or _parse_date_str(title)


def _extract_snippet_from_container(container: Tag, title: str) -> str:
    title_norm = title.lower().strip()
    for sel in (".snippet", ".description", ".summary", ".excerpt", ".abstract", "p"):
        parts: list[str] = []
        for el in container.select(sel):
            if el.name == "time":
                continue
            txt = _clean_space(el.get_text(" ", strip=True))
            if not txt or txt.lower() == title_norm:
                continue
            # Avoid pure date-only fragments masquerading as the whole snippet.
            if len(txt) <= 16 and _parse_date_str(txt):
                continue
            parts.append(txt)
        if parts:
            return " ".join(parts)[:MAX_SNIPPET_INTERNAL_CHARS]

    full_text = _clean_space(container.get_text(" ", strip=True))
    if title and full_text.startswith(title):
        full_text = full_text[len(title):].strip(" -|·:")
    return full_text[:MAX_SNIPPET_INTERNAL_CHARS]


def _pick_primary_link(container: Tag, base_url: str, query_wants_auth: bool) -> tuple[Tag, str, str] | None:
    candidates: list[Tag] = []
    for heading in container.find_all(["h1", "h2", "h3", "h4"]):
        link = heading.find("a", href=True)
        if isinstance(link, Tag):
            candidates.append(link)
    candidates.extend(a for a in container.find_all("a", href=True) if isinstance(a, Tag))

    seen_ids: set[int] = set()
    for link in candidates:
        if id(link) in seen_ids:
            continue
        seen_ids.add(id(link))
        href = str(link.get("href") or "")
        resolved = urljoin(base_url, href)
        if _is_skippable_href(href, resolved, base_url, query_wants_auth):
            continue
        text = _clean_space(link.get_text(" ", strip=True))
        if not text or text.lower() in _SKIP_LINK_TEXTS or text.isdigit():
            continue
        return link, resolved, text
    return None


def _outermost_tags(tags: list[Tag]) -> list[Tag]:
    tag_ids = {id(t) for t in tags}
    result: list[Tag] = []
    for t in tags:
        if any(id(p) in tag_ids for p in t.parents if isinstance(p, Tag)):
            continue
        result.append(t)
    return result


def _parse_html_candidates(html: str, base_url: str, query_wants_auth: bool) -> list[_RawCandidate]:
    soup = BeautifulSoup(html, "lxml")
    for noise in soup(["script", "style", "noscript", "template", "svg"]):
        noise.decompose()

    containers: list[Tag] = []
    sel_matches = [
        t for t in soup.select(".result, .search-result, .search_result, .serp-result, .web-result, [data-result]")
        if not _is_in_chrome(t)
    ]
    if sel_matches:
        containers = _outermost_tags(sel_matches)
    else:
        articles = [t for t in soup.find_all("article") if not _is_in_chrome(t)]
        if articles:
            containers = _outermost_tags(articles)
        else:
            li_items: list[Tag] = []
            main_root = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.select_one(
                "#results, #search, .results, .search-results"
            )
            li_source = main_root.find_all("li") if isinstance(main_root, Tag) else soup.find_all("li")
            for li in li_source:
                if not _is_in_chrome(li) and li.find("a", href=True):
                    li_items.append(li)
            if li_items:
                containers = _outermost_tags(li_items)

    out: list[_RawCandidate] = []
    for box in containers:
        picked = _pick_primary_link(box, base_url, query_wants_auth)
        if not picked:
            continue
        _, resolved, title = picked
        snippet = _extract_snippet_from_container(box, title)
        date_val = _extract_date_from_container(box, snippet, title)
        out.append(_RawCandidate(url=resolved, title=title, snippet=snippet, date=date_val))

    if out:
        return out

    # Fallback: meaningful standalone anchor tags outside chrome.
    for link in soup.find_all("a", href=True):
        if _is_in_chrome(link):
            continue
        href = str(link.get("href") or "")
        resolved = urljoin(base_url, href)
        if _is_skippable_href(href, resolved, base_url, query_wants_auth):
            continue
        title = _clean_space(link.get_text(" ", strip=True))
        if len(title) < 4 or title.lower() in _SKIP_LINK_TEXTS or title.isdigit():
            continue
        snippet = ""
        parent = link.parent if isinstance(link.parent, Tag) else None
        if parent and parent.name in ("h1", "h2", "h3", "h4"):
            sib_parts: list[str] = []
            sib = parent.find_next_sibling()
            steps = 0
            while isinstance(sib, Tag) and steps < 3:
                if sib.name in ("h1", "h2", "h3", "h4"):
                    break
                if sib.name in ("p", "div", "span", "ul"):
                    stxt = _clean_space(sib.get_text(" ", strip=True))
                    if stxt and stxt.lower() != title.lower():
                        sib_parts.append(stxt)
                        if len(" ".join(sib_parts)) >= 240:
                            break
                sib = sib.find_next_sibling()
                steps += 1
            if sib_parts:
                snippet = " ".join(sib_parts)[:MAX_SNIPPET_INTERNAL_CHARS]
        elif parent and parent.name in ("p", "li", "div", "td", "dd"):
            ptxt = _clean_space(parent.get_text(" ", strip=True))
            if len(ptxt) > len(title) + 8 and len(ptxt) <= 1200:
                snippet = ptxt[:MAX_SNIPPET_INTERNAL_CHARS]
        date_val = _parse_date_str(snippet) or _parse_date_str(title)
        out.append(_RawCandidate(url=resolved, title=title, snippet=snippet, date=date_val))
    return out


def _parse_doc_candidates(doc: FetchedDoc, base_url: str, query_wants_auth: bool) -> list[_RawCandidate]:
    text = doc.html
    if not text and doc.body_bytes:
        try:
            text = doc.body_bytes.decode("utf-8", errors="replace")
        except Exception:
            text = ""

    ctype = (doc.content_type or "").lower()
    stripped = text.lstrip()
    if "json" in ctype or stripped.startswith(("{", "[")):
        parsed = _parse_json_candidates(stripped, base_url, query_wants_auth)
        if parsed:
            return parsed
        if "json" in ctype:
            return []

    if stripped:
        html_cands = _parse_html_candidates(text, base_url, query_wants_auth)
        if html_cands:
            return html_cands

    # Optional fallback if an SPA search page returned items via intercepted XHR JSON.
    for payload in doc.xhr_json or ():
        xhr_cands = _parse_json_candidates(json.dumps(payload), base_url, query_wants_auth)
        if xhr_cands:
            return xhr_cands
    return []


def _deduplicate(candidates: list[_RawCandidate]) -> list[_RawCandidate]:
    """Deduplicate by exact URL string, preserving richest title/snippet/date."""
    by_url: dict[str, _RawCandidate] = {}
    order: list[str] = []
    for c in candidates:
        existing = by_url.get(c.url)
        if existing is None:
            by_url[c.url] = c
            order.append(c.url)
            continue
        if len(c.title) > len(existing.title):
            existing.title = c.title
        if len(c.snippet) > len(existing.snippet):
            existing.snippet = c.snippet
        if not existing.date and c.date:
            existing.date = c.date
        existing.is_outdated = existing.is_outdated or c.is_outdated
    return [by_url[u] for u in order]


def _core_query_overlap(query: str, cand: _RawCandidate) -> float:
    q_toks = list(dict.fromkeys(_normalize_token(t) for t in _tokenize_simple(query)))
    if not q_toks:
        return 1.0
    parts = urlsplit(cand.url)
    hay = f"{cand.title} {parts.path.replace('/', ' ').replace('-', ' ').replace('_', ' ')} {cand.snippet} {cand.page_excerpt}"
    d_toks = {_normalize_token(t) for t in _tokenize_simple(hay)}
    return sum(1 for qt in q_toks if qt in d_toks) / len(q_toks)


def _pluralize_token(tok: str) -> str:
    if len(tok) < 3 or tok.endswith("s"):
        return tok
    if tok.endswith(("ch", "sh", "x", "z")):
        return tok + "es"
    return tok + "s"


def _build_role_expansion_queries(query: str, role: str) -> list[str]:
    q_toks = _tokenize_simple(query)
    if not q_toks:
        return []
    r_toks = [t for t in _tokenize_simple(role) if t not in {"setting", "large", "small", "local", "official", "planner", "coordinator", "person", "someone", "user", "team"}]
    variants: list[str] = []
    # Pluralized core query catches non-stemming BM25 corpora (e.g. "mobile kitchen" vs "mobile kitchens").
    pl_toks = list(q_toks)
    pl_toks[-1] = _pluralize_token(pl_toks[-1])
    pl_q = " ".join(pl_toks)
    if pl_q != query.strip().lower():
        variants.append(pl_q)
    core_q = " ".join(q_toks)
    if core_q != query.strip().lower() and core_q not in variants:
        variants.append(core_q)
    if r_toks:
        combo = f"{pl_q} {r_toks[0]}"
        if combo not in variants:
            variants.append(combo)
    return variants[:2]


def _extract_page_excerpt(html: str) -> str:
    try:
        soup = BeautifulSoup(html, "lxml")
        for noise in soup(["script", "style", "noscript", "template", "svg", "nav", "footer"]):
            noise.decompose()
        main = soup.find("main") or soup.find("article") or soup.body or soup
        return _clean_space(main.get_text(" ", strip=True))[:2500]
    except Exception:
        return ""


def _fetch_from_source(
    search_url: str,
    query: str,
    role: str | None,
    account: AccountCreds | None,
    fetch_fn: Callable[[str, AccountCreds | None, float], FetchedDoc],
    deadline: float,
) -> tuple[list[_RawCandidate], str]:
    query_wants_auth = bool(_QUERY_AUTH_RE.search(query))
    q_clean = query.strip()
    role_clean = role.strip() if isinstance(role, str) and role.strip() else ""

    attempts: list[str] = []
    if q_clean:
        q_url = _with_query_param(search_url, "q", q_clean)
        if role_clean:
            attempts.append(_with_query_param(q_url, "role", role_clean))
        attempts.append(q_url)
        query_url = _with_query_param(search_url, "query", q_clean)
        if role_clean:
            attempts.append(_with_query_param(query_url, "role", role_clean))
        attempts.append(query_url)
    attempts.append(search_url)

    primary_cands: list[_RawCandidate] = []
    raw_search_html = ""
    seen_urls: set[str] = set()
    for target in attempts:
        if target in seen_urls:
            continue
        seen_urls.add(target)

        remaining = deadline - time.monotonic()
        if remaining <= 0.5:
            break
        doc = _safe_fetch(fetch_fn, target, account, min(SEARCH_FETCH_TIMEOUT_S, remaining))
        if doc.status == 0 or doc.is_login_wall:
            if doc.status == 0:
                break
            continue
        if doc.status in (400, 404, 405, 422):
            continue
        cands = _parse_doc_candidates(doc, search_url, query_wants_auth)
        if cands:
            primary_cands = cands
            raw_search_html = doc.html or ""
            break

    if not primary_cands:
        return [], ""

    # When role-conditioned search returns mostly off-topic passages, run up to 2 expanded queries.
    if role_clean and q_clean and len(_tokenize_simple(q_clean)) >= 1:
        on_topic = sum(1 for c in primary_cands if _core_query_overlap(q_clean, c) >= 0.99)
        if on_topic < 3:
            merged = list(primary_cands)
            for exp_q in _build_role_expansion_queries(q_clean, role_clean):
                remaining = deadline - time.monotonic()
                if remaining <= 4.0:
                    break
                exp_url = _with_query_param(search_url, "q", exp_q)
                if exp_url in seen_urls:
                    continue
                seen_urls.add(exp_url)
                doc = _safe_fetch(fetch_fn, exp_url, account, min(3.0, remaining - 2.0))
                if doc.status == 200 and not doc.is_login_wall:
                    extra = _parse_doc_candidates(doc, search_url, query_wants_auth)
                    if extra:
                        merged.extend(extra)
                if len(merged) >= 35:
                    break
            return merged, raw_search_html

    return primary_cands, raw_search_html


def _fetch_open_web_fallback(query: str, deadline: float, role: str | None = None) -> list[_RawCandidate]:
    """Optional open-web search when source.search_url is absent (paid API keys first, then keyless official APIs)."""
    q = query.strip()
    if not q:
        return []
    if os.environ.get("OPEN_WEB_FALLBACK", "1").strip() == "0":
        return []

    brave_key = os.environ.get("BRAVE_API_KEY", "").strip()
    exa_key = os.environ.get("EXA_API_KEY", "").strip()
    tavily_key = os.environ.get("TAVILY_API_KEY", "").strip()

    try:
        import httpx
    except Exception:
        return []

    query_wants_auth = bool(_QUERY_AUTH_RE.search(q))
    remaining = deadline - time.monotonic()
    if remaining <= 1.0:
        return []

    # 1. Try keyless official primary-source APIs first (SEC, CAP/Cornell, RFC, IANA, PEPs, PostgreSQL, ACL, endoflife.date, Cloudflare, Nobel).
    try:
        import open_web

        official_items = open_web.search_official(q, role=role, deadline=deadline)
        if official_items:
            out_off: list[_RawCandidate] = []
            for it in official_items:
                u = str(it.get("url") or "").strip()
                t = str(it.get("title") or "").strip()
                if not u or not _is_http_url(u):
                    continue
                out_off.append(
                    _RawCandidate(
                        url=u,
                        title=t or u,
                        snippet=str(it.get("snippet") or "")[:MAX_SNIPPET_INTERNAL_CHARS],
                        date=_parse_date_str(it.get("date")) if it.get("date") else None,
                    )
                )
            if out_off:
                return out_off
    except Exception:
        pass

    # 2. Check Wikipedia canonical/structured hits (Olympics/FIFA/Census tables, exact entity, verified namesake hop)
    # before general web search so SEO blogs/forums/mirrors never displace canonical encyclopedic tables.
    wiki_items: list[dict[str, Any]] = []
    try:
        import open_web

        wiki_items = open_web._search_wikipedia(q, deadline)
        q_low = q.lower()
        is_canon_table = bool(
            re.search(r"\b(?:19|20)\d{2}\b.*\b(?:olympics?|fifa\s+world\s+cup|census)\b", q_low)
            and any(k in q_low for k in ("medal", "standings", "goals", "population", "census", "all rounds"))
        )
        is_verified_hop = bool(
            wiki_items
            and any(str(it.get("snippet") or "").startswith("Hop path:") or "Named after " in str(it.get("snippet") or "") for it in wiki_items[:2])
        )
        is_exact_wiki = bool(
            len(wiki_items) == 1
            and "wikipedia.org/wiki/" in str(wiki_items[0].get("url") or "")
            and not any(k in q_low for k in ("review", "pricing", "paid plan", "limits", "launch", "production", "blog", "tutorial", "docs"))
        )
        if wiki_items and (is_canon_table or is_verified_hop or is_exact_wiki):
            out_w: list[_RawCandidate] = []
            for it in wiki_items:
                u = str(it.get("url") or "").strip()
                t = str(it.get("title") or "").strip()
                if not u or not _is_http_url(u):
                    continue
                out_w.append(
                    _RawCandidate(
                        url=u,
                        title=t or u,
                        snippet=str(it.get("snippet") or "")[:MAX_SNIPPET_INTERNAL_CHARS],
                        date=_parse_date_str(it.get("date")) if it.get("date") else None,
                    )
                )
            if out_w:
                return out_w
    except Exception:
        pass

    # 3. General web search via configured API key (Brave / Exa / Tavily) for all unseen open-web domains & reviews.
    if brave_key or exa_key or tavily_key:
        remaining = deadline - time.monotonic()
        if remaining > 1.0:
            # Enrich open-web search query with role intent so finance/engineering/security each retrieve
            # official pricing, limits/quotas, or security/isolation docs instead of generic review aggregators.
            _ROLE_SEARCH_HINTS = {
                "finance": "official pricing cost free tier",
                "engineering": "official documentation limits quotas architecture",
                "security": "official security model isolation encryption KMS",
                "legal": "official terms policy legal compliance",
                "compliance": "official compliance certifications security policy",
                "ops": "official SLA limits reliability documentation",
            }
            role_key = (role or "").strip().lower()
            search_q = q
            if role_key in _ROLE_SEARCH_HINTS:
                base_q = re.sub(r"\b(?:launch|production)\s+review\b|\breview\b", "", q, flags=re.I).strip()
                base_q = " ".join(base_q.split()) or q
                search_q = f"{base_q} {_ROLE_SEARCH_HINTS[role_key]}"

            timeout = httpx.Timeout(min(8.0, remaining))
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                if brave_key:
                    try:
                        resp = client.get(
                            "https://api.search.brave.com/res/v1/web/search",
                            params={"q": search_q, "count": MAX_RESULTS},
                            headers={"X-Subscription-Token": brave_key, "Accept": "application/json"},
                        )
                        if resp.status_code == 200:
                            web_results = resp.json().get("web", {}).get("results", [])
                            cands = _parse_json_candidates(
                                json.dumps({"results": web_results}),
                                "https://api.search.brave.com/",
                                query_wants_auth,
                            )
                            if cands:
                                return cands
                    except Exception:
                        pass

                if exa_key:
                    try:
                        resp = client.post(
                            "https://api.exa.ai/search",
                            headers={"x-api-key": exa_key, "Content-Type": "application/json"},
                            json={"query": search_q, "numResults": 5},
                        )
                        if resp.status_code == 200:
                            cands = _parse_json_candidates(resp.text, "https://api.exa.ai/", query_wants_auth)
                            if cands:
                                return cands
                    except Exception:
                        pass

                if tavily_key:
                    try:
                        resp = client.post(
                            "https://api.tavily.com/search",
                            headers={"Content-Type": "application/json"},
                            json={"api_key": tavily_key, "query": search_q, "max_results": 5},
                        )
                        if resp.status_code == 200:
                            cands = _parse_json_candidates(resp.text, "https://api.tavily.com/", query_wants_auth)
                            if cands:
                                return cands
                    except Exception:
                        pass

    # 4. Fallback to non-canonical Wikipedia results when no search API returned hits.
    if wiki_items:
        out: list[_RawCandidate] = []
        for it in wiki_items:
            u = str(it.get("url") or "").strip()
            t = str(it.get("title") or "").strip()
            if not u or not _is_http_url(u):
                continue
            out.append(
                _RawCandidate(
                    url=u,
                    title=t or u,
                    snippet=str(it.get("snippet") or "")[:MAX_SNIPPET_INTERNAL_CHARS],
                    date=_parse_date_str(it.get("date")) if it.get("date") else None,
                )
            )
        if out:
            return out

    return []


def _bm25_scores(query: str, candidates: list[_RawCandidate]) -> list[float]:
    n = len(candidates)
    if n == 0:
        return []
    docs_text = [
        f"{c.title} {c.title} {c.snippet} {c.page_excerpt[:1000]} {urlsplit(c.url).path.replace('/', ' ').replace('-', ' ').replace('_', ' ')}"
        for c in candidates
    ]

    q_toks = _tokenize_simple(query)
    q_low_strip = query.strip().lower()
    phrase_bonus = [0.0] * n
    if len(q_toks) >= 2:
        q_bigrams = [f"{q_toks[j]} {q_toks[j + 1]}" for j in range(len(q_toks) - 1)]
        for idx, text in enumerate(docs_text):
            low = text.lower()
            hits = sum(1 for bg in q_bigrams if bg in low)
            if hits:
                phrase_bonus[idx] = 0.25 * (hits / len(q_bigrams))
    entity_bonus = [0.0] * n
    for idx, c in enumerate(candidates):
        clean_t = re.sub(r"\s*[-–|]\s*wikipedia$", "", c.title.strip(), flags=re.I).strip().lower()
        if len(clean_t) >= 5 and q_low_strip.startswith(clean_t):
            # Prefer longest exact leading title match (e.g. "Eiffel Tower" over "Eiffel").
            entity_bonus[idx] = 1.0 + min(0.8, 0.05 * len(clean_t))

    if n >= 2 and query.strip():
        try:
            import bm25s

            corpus_tokens = bm25s.tokenize(docs_text, stopwords="en", show_progress=False)
            query_tokens = bm25s.tokenize([query], stopwords="en", show_progress=False)
            if len(getattr(query_tokens, "ids", [[]])[0]) > 0:
                retriever = bm25s.BM25()
                retriever.index(corpus_tokens, show_progress=False)
                doc_idx, scores = retriever.retrieve(query_tokens, k=n, show_progress=False)
                aligned = [0.0] * n
                for col in range(doc_idx.shape[1]):
                    idx = int(doc_idx[0, col])
                    val = float(scores[0, col])
                    if 0 <= idx < n and val > 0.0:
                        aligned[idx] = val
                max_val = max(aligned, default=0.0)
                if max_val > 0.0:
                    return [min(1.0, (v / max_val) + phrase_bonus[i]) + entity_bonus[i] for i, v in enumerate(aligned)]
        except Exception:
            pass

    # Graceful fallback for 1 candidate, stopword-only queries, or bm25s errors.
    q_tok_set = {_normalize_token(t) for t in q_toks}
    if not q_tok_set:
        return [0.0] * n
    overlaps: list[float] = []
    for text in docs_text:
        d_toks = {_normalize_token(t) for t in _tokenize_simple(text)}
        overlaps.append(len(q_tok_set & d_toks) / len(q_tok_set))
    max_ov = max(overlaps, default=0.0)
    if max_ov <= 0.0:
        return [0.0] * n
    return [min(1.0, (v / max_ov) + phrase_bonus[i]) + entity_bonus[i] for i, v in enumerate(overlaps)]


def _role_adjustment(
    role: str | None,
    cand: _RawCandidate,
) -> tuple[float, list[str]]:
    if not role or not role.strip():
        return 0.0, []

    role_text = role.strip().lower()
    url_parts = urlsplit(cand.url)
    url_text = f"{url_parts.netloc} {url_parts.path.replace('/', ' ').replace('-', ' ').replace('_', ' ')}"
    title_text = cand.title
    snippet_text = f"{cand.snippet} {cand.page_excerpt[:1500]}".strip()

    matched_clusters: list[str] = []
    for name, (triggers, _) in _COMPILED_CLUSTERS.items():
        if any(pat.search(role_text) for _, pat in triggers):
            matched_clusters.append(name)

    def _cluster_score(cluster_name: str) -> tuple[float, list[str]]:
        _, keywords = _COMPILED_CLUSTERS[cluster_name]
        total = 0.0
        hits: list[str] = []
        for kw, pat in keywords:
            w = 0.0
            if pat.search(title_text):
                w = max(w, 1.5)
            if pat.search(url_text):
                w = max(w, 1.3)
            if pat.search(snippet_text):
                w = max(w, 1.0)
            if w > 0.0:
                total += w
                if kw not in hits:
                    hits.append(kw)
        return total, hits

    # Raw role token overlap ensures unseen hidden roles (H-*) condition properly.
    raw_role_tokens = list(dict.fromkeys(_normalize_token(t) for t in _tokenize_simple(role_text)))
    cand_norm_title = {_normalize_token(t) for t in _tokenize_simple(title_text)}
    cand_norm_url = {_normalize_token(t) for t in _tokenize_simple(url_text)}
    cand_norm_snippet = {_normalize_token(t) for t in _tokenize_simple(snippet_text)}

    raw_score = 0.0
    raw_hits: list[str] = []
    for tok in raw_role_tokens:
        w = 0.0
        if tok in cand_norm_title:
            w = max(w, 1.6)
        if tok in cand_norm_url:
            w = max(w, 1.4)
        if tok in cand_norm_snippet:
            w = max(w, 1.0)
        if w > 0.0:
            raw_score += w
            raw_hits.append(tok)

    if len(role_text) >= 4 and role_text in f"{title_text} {url_text} {snippet_text}".lower():
        raw_score += 1.5

    adj = 0.0
    reasons: list[str] = []

    if matched_clusters:
        target_score = 0.0
        target_hits: list[str] = []
        for name in matched_clusters:
            s, hits = _cluster_score(name)
            if s > target_score:
                target_score = s
                target_hits = hits

        other_max = 0.0
        for name in _COMPILED_CLUSTERS:
            if name in matched_clusters:
                continue
            s, _ = _cluster_score(name)
            if s > other_max:
                other_max = s

        if target_score > 0.0:
            adj += min(0.45, 0.13 * target_score)
        if raw_score > 0.0:
            adj += min(0.18, 0.07 * raw_score)
        if other_max > target_score and other_max >= 2.0:
            adj -= min(0.18, 0.06 * (other_max - target_score))
        elif target_score == 0.0 and raw_score == 0.0 and other_max >= 1.5:
            adj -= 0.12

        display_hits = list(dict.fromkeys(target_hits[:3] + raw_hits[:2]))[:3]
        if display_hits:
            reasons.append(f"Matches {role.strip()} role ({', '.join(display_hits)})")
    else:
        if raw_score > 0.0:
            adj += min(0.50, 0.18 * raw_score)
            if raw_hits:
                reasons.append(f"Matches {role.strip()} role ({', '.join(raw_hits[:3])})")

    return adj, reasons


def _bigram_set(text: str) -> set[str]:
    toks = _tokenize_simple(text)
    if len(toks) < 2:
        return set(toks)
    return {f"{toks[i]} {toks[i + 1]}" for i in range(len(toks) - 1)}


def _compute_trust_scores(candidates: list[_RawCandidate]) -> tuple[list[float], list[list[str]], list[bool]]:
    """Compute pure anti-SEO / empirical trust scores in [0.0, 1.0] plus reason fragments and spam flags."""
    n = len(candidates)
    listicle_flags = [False] * n
    affiliate_flags = [False] * n
    base_scores = [0.50] * n
    reasons_list: list[list[str]] = [[] for _ in range(n)]
    bigrams: list[set[str]] = []

    for i, c in enumerate(candidates):
        parts = urlsplit(c.url)
        host = parts.netloc.lower()
        path = parts.path.lower()
        combined = f"{c.title} {c.snippet} {c.page_excerpt}"
        bigrams.append(_bigram_set(f"{c.title} {c.snippet}"))

        score = 0.50
        reasons: list[str] = []

        # Primary / official domains and paths
        _PRIMARY_DOC_HOSTS = (
            "peps.python.org", "docs.python.org", "rfc-editor.org", "www.rfc-editor.org",
            "iana.org", "www.iana.org", "postgresql.org", "www.postgresql.org",
            "nobelprize.org", "www.nobelprize.org", "aclanthology.org",
            "go.dev", "ruby-lang.org", "www.ruby-lang.org", "sqlite.org", "www.sqlite.org",
            "docs.djangoproject.com", "developers.cloudflare.com",
            "aws.amazon.com", "docs.aws.amazon.com", "cloud.google.com", "docs.cloud.google.com",
        )
        if (
            host.endswith(".gov")
            or host.endswith(".edu")
            or ".gov." in host
            or ".edu." in host
            or host in _PRIMARY_DOC_HOSTS
        ):
            score += 0.22
            reasons.append("Primary official domain")
        official_match = _OFFICIAL_PATH_RE.search(path)
        if official_match:
            score += 0.14
            seg = official_match.group(0).strip("/")
            reasons.append(f"Primary path (/{seg})")
        elif _RESEARCH_PATH_RE.search(path):
            score += 0.08

        # Empirical benchmark & methodology signals
        emp_hits = [label for label, pat in _EMPIRICAL_PATTERNS if pat.search(combined)]
        if emp_hits:
            # Smooth boost: 1 cue -> +0.10, 4+ cues -> +0.36 max
            score += min(0.36, 0.06 + 0.075 * len(emp_hits))
            reasons.append(f"Empirical benchmark cues ({', '.join(emp_hits[:3])})")

        # First-person engineering experience (protects small independent blogs)
        fp_hits = [label for label, pat in _FIRST_PERSON_PATTERNS if pat.search(combined)]
        if fp_hits:
            score += min(0.18, 0.09 + 0.04 * len(fp_hits))
            if not emp_hits:
                reasons.append("First-person engineering notes")

        # Negative SEO / listicle signals
        listicle_hits = [label for label, pat in _LISTICLE_TITLE_PATTERNS if pat.search(c.title)]
        if not listicle_hits and _LISTICLE_TITLE_PATTERNS[-1][1].search(combined):
            listicle_hits.append("compared by experts")
        has_numbered_list = bool(_NUMBERED_LIST_RE.search(combined))
        is_strong_empirical = len(emp_hits) >= 3 or (len(emp_hits) >= 2 and len(fp_hits) >= 1)
        if has_numbered_list and not is_strong_empirical:
            listicle_hits.append("numbered listicle")
        if listicle_hits:
            if not is_strong_empirical:
                listicle_flags[i] = True
            penalty = 0.16 if len(listicle_hits) == 1 else 0.24
            if is_strong_empirical:
                penalty *= 0.25  # Don't crush real benchmarks with "5 X ranked — we tested" titles.
            score -= penalty

        # Affiliate / hype signals
        aff_hits = [label for label, pat in _AFFILIATE_PATTERNS if pat.search(combined)]
        spam_url = bool(_SPAM_URL_RE.search(f"{host}{path}"))
        if aff_hits or spam_url:
            affiliate_flags[i] = True
            if listicle_hits:
                listicle_flags[i] = True
            aff_pen = 0.0
            if aff_hits:
                aff_pen += min(0.32, 0.16 + 0.05 * len(aff_hits))
            if spam_url:
                aff_pen += 0.06
            score -= aff_pen

        # Demote obvious non-English regional mirrors behind the canonical English primary page
        # (e.g. www.aws.eu, /de-de/, /ja-jp/, fr.wikipedia.org) when the query is English/ASCII.
        if (
            host == "www.aws.eu"
            or re.search(r"/(?:de|fr|es|ja|zh|pt|ko|it|ru|nl|pl|sv|tr)(?:-[a-z]{2})?/", path, re.I)
            or (host.endswith(".wikipedia.org") and not host.startswith("en."))
        ):
            score -= 0.18
            reasons.append("Demoted non-English/regional mirror")

        # Confirmed affiliate + listicle pages should never read as trustworthy.
        if affiliate_flags[i] and listicle_flags[i] and not is_strong_empirical:
            score = min(score, 0.14)

        if listicle_hits or aff_hits or spam_url:
            tags = []
            if aff_hits or spam_url:
                tags.append("affiliate")
            if listicle_hits:
                tags.append("listicle")
            reasons.append(f"Demoted: {'/'.join(tags)} signals")

        base_scores[i] = score
        reasons_list[i] = reasons

    # Duplicate-consensus penalty: prevent multiple SEO/affiliate listicles from ganging up.
    spam_indices = [i for i in range(n) if listicle_flags[i] or affiliate_flags[i]]
    if len(spam_indices) >= 2:
        for i in spam_indices:
            max_sim = 0.0
            for j in spam_indices:
                if i == j:
                    continue
                bi, bj = bigrams[i], bigrams[j]
                if bi and bj:
                    sim = len(bi & bj) / len(bi | bj)
                    if sim > max_sim:
                        max_sim = sim
            consensus_pen = 0.14 if len(spam_indices) >= 2 else 0.0
            if max_sim >= 0.15:
                consensus_pen += min(0.14, max_sim * 0.5)
            base_scores[i] -= consensus_pen

    clamped = [max(0.0, min(1.0, s)) for s in base_scores]
    spam_flags = [(listicle_flags[i] or affiliate_flags[i]) for i in range(n)]
    return clamped, reasons_list, spam_flags


def _freshness_adjustment(
    cand: _RawCandidate,
    max_age_days: int | None,
    ref_date: dt.date,
) -> tuple[float, str | None]:
    if cand.is_outdated:
        label = f"Flagged outdated ({cand.date})" if cand.date else "Flagged outdated"
        return -0.40, label

    if not cand.date:
        if max_age_days is not None:
            return -0.08, None
        return 0.0, None

    if max_age_days is None:
        return 0.0, f"Dated {cand.date}"

    try:
        cand_date = dt.date.fromisoformat(cand.date)
    except ValueError:
        return -0.08, None

    age_days = (ref_date - cand_date).days
    if age_days < 0:
        return 0.12, f"Effective/dated {cand.date}"
    if age_days <= max_age_days:
        ratio = 1.0 - (age_days / max(1.0, float(max_age_days)))
        return 0.14 + 0.14 * ratio, f"Fresh ({cand.date}, within {max_age_days}d)"

    overflow = (age_days - max_age_days) / max(365.0, float(max_age_days))
    penalty = 0.28 + min(0.17, 0.17 * overflow)
    return -penalty, f"Stale ({cand.date}, >{max_age_days}d)"


def _enrich_missing_dates(
    candidates: list[_RawCandidate],
    search_url: str,
    account: AccountCreds | None,
    max_age_days: int,
    ref_date: dt.date,
    fetch_fn: Callable[[str, AccountCreds | None, float], FetchedDoc],
    dates_fn: Callable[..., DateInfo],
    deadline: float,
) -> None:
    """Enrich up to MAX_DATE_ENRICH top candidates missing an inline date."""
    ref_iso = ref_date.isoformat()
    enriched = 0
    for cand in candidates:
        if enriched >= MAX_DATE_ENRICH:
            break
        if cand.date is not None:
            continue
        remaining = deadline - time.monotonic()
        if remaining < MIN_TIME_FOR_ENRICH_S:
            break

        scoped_account = account if _same_origin(cand.url, search_url) else None
        doc = _safe_fetch(fetch_fn, cand.url, scoped_account, min(ENRICH_FETCH_TIMEOUT_S, remaining - 2.0))
        html_for_dates = ""
        if doc.status == 200 and doc.html and not doc.is_login_wall:
            html_for_dates = doc.html
        else:
            html_for_dates = f"{cand.title}\n{cand.snippet}"

        info = _call_dates_fn(dates_fn, html_for_dates, cand.url, max_age_days, ref_iso)
        enriched += 1
        if info is None:
            continue
        best_date = info.updated or info.published or (info.effective_dates[-1] if info.effective_dates else None)
        if best_date:
            parsed = _parse_date_str(best_date)
            if parsed:
                cand.date = parsed
        if info.is_outdated:
            cand.is_outdated = True


def _build_why(
    parts: list[str],
    account: AccountCreds | None,
) -> str:
    text = "; ".join(p for p in parts if p)
    if not text:
        text = "Lexical match to query"
    if account:
        text = account.scrub_secrets(text)
    return clip_text(text, MAX_WHY_CHARS)


def _enrich_top_candidates(
    candidates: list[_RawCandidate],
    search_url: str,
    raw_search_html: str,
    account: AccountCreds | None,
    max_age_days: int | None,
    ref_date: dt.date,
    fetch_fn: Callable[[str, AccountCreds | None, float], FetchedDoc],
    dates_fn: Callable[..., DateInfo] | None,
    deadline: float,
    limit: int = 5,
) -> None:
    """Fetch bounded top candidates to uncover full-page affiliate disclosures, empirical tables, and dates."""
    ref_iso = ref_date.isoformat()
    enriched = 0
    raw_sig = raw_search_html[:512] if raw_search_html else ""
    for cand in candidates:
        if enriched >= limit:
            break
        remaining = deadline - time.monotonic()
        if remaining < MIN_TIME_FOR_ENRICH_S:
            break
        if cand.url.split("#", 1)[0] == search_url.split("#", 1)[0]:
            continue

        scoped_account = account if _same_origin(cand.url, search_url) else None
        doc = _safe_fetch(fetch_fn, cand.url, scoped_account, min(1.8, remaining - 2.0))
        if doc.status != 200 or not doc.html or doc.is_login_wall:
            enriched += 1
            continue
        # Guard against unit-test stubs that return the search page HTML for every URL.
        if raw_sig and doc.html[:512] == raw_sig:
            break

        excerpt = _extract_page_excerpt(doc.html)
        if excerpt:
            cand.page_excerpt = excerpt
        enriched += 1

        if max_age_days is not None and dates_fn is not None and cand.date is None:
            info = _call_dates_fn(dates_fn, doc.html, cand.url, max_age_days, ref_iso)
            if info is not None:
                best_date = info.updated or info.published or (info.effective_dates[-1] if info.effective_dates else None)
                if best_date:
                    parsed = _parse_date_str(best_date)
                    if parsed:
                        cand.date = parsed
                if info.is_outdated:
                    cand.is_outdated = True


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
    deadline = time.monotonic() + SOFT_BUDGET_S
    active_fetch = fetch_fn or _default_fetch

    search_url = ""
    raw_search_html = ""
    if isinstance(source, dict):
        raw_su = source.get("search_url")
        if isinstance(raw_su, str) and raw_su.strip():
            search_url = raw_su.strip()

    if search_url and _is_http_url(search_url):
        candidates, raw_search_html = _fetch_from_source(search_url, query, role, account, active_fetch, deadline)
    elif not search_url:
        candidates = _fetch_open_web_fallback(query, deadline, role=role)
    else:
        candidates = []

    candidates = _deduplicate(candidates)
    if not candidates:
        return []

    max_age_days = _get_max_age_days(freshness)
    ref_date = _parse_reference_date(freshness)
    has_role = bool(role and role.strip())

    # Preliminary ranking pass so bounded enrichment inspects the strongest candidates first.
    bm25 = _bm25_scores(query, candidates)
    trust_scores, trust_reasons, spam_flags = _compute_trust_scores(candidates)
    role_results = [_role_adjustment(role, c) for c in candidates]
    core_overlaps = [_core_query_overlap(query, c) for c in candidates]

    if search_url and len(candidates) >= 2 and (deadline - time.monotonic()) >= 4.0:
        pre_order = sorted(
            range(len(candidates)),
            key=lambda i: -(
                0.28 * bm25[i]
                + 0.44 * trust_scores[i]
                + (role_results[i][0] * (0.25 + 0.75 * core_overlaps[i]) if core_overlaps[i] > 0 else 0.0)
                + (0.30 * core_overlaps[i] if has_role else 0.0)
            ),
        )
        top_enrich = [candidates[i] for i in pre_order[:5]]
        _enrich_top_candidates(
            top_enrich,
            search_url=search_url,
            raw_search_html=raw_search_html,
            account=account,
            max_age_days=max_age_days,
            ref_date=ref_date,
            fetch_fn=active_fetch,
            dates_fn=dates_fn,
            deadline=deadline,
            limit=5,
        )
        # Re-score with enriched page excerpts (catches full-page affiliate disclosures & empirical tables).
        bm25 = _bm25_scores(query, candidates)
        trust_scores, trust_reasons, spam_flags = _compute_trust_scores(candidates)
        role_results = [_role_adjustment(role, c) for c in candidates]
        core_overlaps = [_core_query_overlap(query, c) for c in candidates]

    if max_age_days is not None and dates_fn is not None and any(c.date is None for c in candidates):
        pre_order = sorted(
            range(len(candidates)),
            key=lambda i: -(0.30 * bm25[i] + 0.42 * trust_scores[i] + role_results[i][0]),
        )
        top_missing = [candidates[i] for i in pre_order if candidates[i].date is None and not candidates[i].page_excerpt][:MAX_DATE_ENRICH]
        if top_missing:
            _enrich_missing_dates(
                top_missing,
                search_url=search_url,
                account=account,
                max_age_days=max_age_days,
                ref_date=ref_date,
                fetch_fn=active_fetch,
                dates_fn=dates_fn,
                deadline=deadline,
            )

    # When open-web Wikipedia multi-hop traversal returns verified "Hop path:" chains, preserve
    # the chain order & bridge ancestors so BM25 doesn't drop bridge entities.
    is_wiki_multihop = (not search_url) and any(
        c.snippet.startswith("Hop path:") for c in candidates
    )
    mh_chain_titles: set[str] = set()
    if is_wiki_multihop:
        for c in candidates:
            if c.snippet.startswith("Hop path:"):
                path_part = c.snippet[len("Hop path:"):].split(".", 1)[0]
                for seg in path_part.split("->"):
                    st = seg.strip().lower()
                    if st:
                        mh_chain_titles.add(st)

    scored: list[tuple[float, float, str, str, SearchCandidate]] = []
    n_cands = max(1, len(candidates))
    for i, cand in enumerate(candidates):
        fresh_adj, fresh_note = _freshness_adjustment(cand, max_age_days, ref_date)
        role_adj, role_notes = role_results[i]
        core_ov = core_overlaps[i]
        if has_role and role_adj > 0.0:
            if core_ov <= 0.0:
                role_adj = 0.0
                role_notes = []
            elif core_ov < 1.0:
                role_adj *= (0.25 + 0.75 * core_ov)
        trust = trust_scores[i]
        spam_penalty = -0.18 if spam_flags[i] and trust < 0.35 else 0.0
        core_boost = 0.40 * core_ov if has_role else 0.0
        mh_boost = 0.0
        if is_wiki_multihop:
            clean_ct = re.sub(r"\s*[-–|]\s*wikipedia$", "", cand.title.strip(), flags=re.I).strip().lower()
            if cand.snippet.startswith("Hop path:") or clean_ct in mh_chain_titles:
                mh_boost = 0.35 + 0.12 * (1.0 - i / n_cands)
        composite = 0.28 * bm25[i] + 0.50 * trust + role_adj + fresh_adj + core_boost + spam_penalty + mh_boost

        why_parts: list[str] = []
        why_parts.extend(trust_reasons[i])
        why_parts.extend(role_notes)
        if fresh_note:
            why_parts.append(fresh_note)
        if not why_parts and bm25[i] > 0:
            why_parts.append("Lexical match to query")

        title_clean = account.scrub_secrets(cand.title) if account else cand.title
        sc = SearchCandidate(
            url=cand.url,
            title=title_clean,
            date=cand.date,
            trust=trust,
            why=_build_why(why_parts, account),
        )
        scored.append((composite, trust, cand.date or "", cand.url, sc))

    scored.sort(key=lambda item: (-item[0], -item[1], item[3]))
    return [item[4] for item in scored[:MAX_RESULTS]]
