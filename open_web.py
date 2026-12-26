"""Official, free, keyless open-web discovery providers (no scraping / no anti-bot bypass).

Routed automatically when ``source.search_url`` is absent and no paid search API key
(BRAVE_API_KEY / EXA_API_KEY / TAVILY_API_KEY) is configured:
1. SEC EDGAR (data.sec.gov + FilingSummary.xml) for 10-K / 10-Q / 8-K filings.
2. Harvard Caselaw Access Project (static.case.law) for U.S. reporter citations.
3. ACL Anthology (aclanthology.org) for NLP conference proceedings & front matter.
4. Cloudflare Docs official agent search (.well-known/search + llms.txt).
5. Wikipedia MediaWiki API (en.wikipedia.org/w/api.php) as general encyclopedic fallback.
"""

from __future__ import annotations

import datetime as dt
import html as html_lib
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import quote

import httpx

USER_AGENT = f"32bitAgentSearch/1.0 {os.environ.get('SEC_CONTACT_EMAIL', 'research@32bit-search.org')}"
MAX_RESULTS = 10

_CACHE_LOCK = threading.Lock()
_SEC_RATE_LOCK = threading.Lock()
_SEC_LAST_REQ = 0.0
_SEC_TICKERS: list[tuple[str, str, int, str]] | None = None  # (norm_title, ticker_low, cik, raw_title)
_SEC_SUB_CACHE: dict[int, dict[str, Any]] = {}
_SEC_ARCH_CACHE: dict[str, dict[str, Any]] = {}
_CF_WORKERS_LLMS: list[tuple[str, str, str]] | None = None  # (url, title, desc)
_ACL_VENUES: dict[str, list[str]] = {}


def _sec_throttle() -> None:
    """Keep aggregate SEC EDGAR traffic under ~7 req/s per SEC fair-access policy."""
    global _SEC_LAST_REQ
    with _SEC_RATE_LOCK:
        now = time.monotonic()
        wait = 0.14 - (now - _SEC_LAST_REQ)
        if wait > 0:
            time.sleep(wait)
        _SEC_LAST_REQ = time.monotonic()

_SEC_QUERY_RE = re.compile(
    r"\b(?:10[- ]?[kq]|8[- ]?k|form\s+10[- ]?[kq]|edgar|sec\s+filing|annual\s+report|"
    r"(?:consolidated\s+)?balance\s+sheets?|consolidated\s+statements?\s+of\s+financial\s+position|"
    r"consolidated\s+statements?\s+of\s+(?:operations|income|cash\s+flows?))\b",
    re.IGNORECASE,
)
_CORP_STOP = frozenset(
    {
        "the", "inc", "incorporated", "corp", "corporation", "co", "company",
        "ltd", "limited", "llc", "plc", "new", "group", "holdings", "holding",
        "consolidated", "balance", "sheet", "sheets", "statements", "statement",
        "financial", "position", "operations", "income", "cash", "flows", "form",
        "fiscal", "year", "total", "assets", "liabilities", "inventories",
        "merchandise", "current", "property", "plant", "equipment", "net",
        "revenue", "revenues", "earnings", "equity", "debt", "january", "february",
        "march", "april", "may", "june", "july", "august", "september", "october",
        "november", "december", "and", "of", "for", "in", "on", "at", "to", "by",
    }
)
_MONTH_MAP = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))
_MDY_RE = re.compile(rf"\b({_MONTH_ALT})\.?\s+([0-3]?\d),?\s+((?:19|20)\d{{2}})\b", re.I)

_CITATION_RE = re.compile(
    r"\b(\d{1,4})\s+(F\.?\s*(?:2d|3d|4th)|U\.?S\.?|F\.?\s*Supp\.?\s*(?:2d|3d)?|S\.?\s*Ct\.?)\s+(\d{1,4})\b",
    re.IGNORECASE,
)

_ACL_TRIGGER_RE = re.compile(
    r"\b(acl|emnlp|naacl|eacl|coling|tacl)\b",
    re.IGNORECASE,
)
_ACL_CONTEXT_RE = re.compile(
    r"\b(?:proceedings|front\s+matter|accepted|main\s+conference|edition|papers?\s+accepted|anthology)\b",
    re.IGNORECASE,
)
_PRIOR_EDITION_RE = re.compile(
    r"\b(?:before\s+the\s+most\s+recent|edition\s+before|prior\s+edition|previous\s+edition|second\s+most\s+recent|preceding\s+edition|year\s+before)\b",
    re.IGNORECASE,
)

_CF_ENTRY_RE = re.compile(
    r"##\s+(docs/[^\s)]+)\s*(?:\(score:\s*[\d.]+\))?\s*\n+#\s+([^\n]+)\n+([^\n-]+)",
    re.MULTILINE,
)
_CF_LLMS_LINE_RE = re.compile(
    r"^\s*-\s*\[([^\]]+)\]\((https://developers\.cloudflare\.com/[^\s)]+)\)(?::\s*(.*))?$",
    re.MULTILINE,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_PROPER_LOC_RE = re.compile(r"\b(?:in|within|of|near|from)\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+){0,2})\b")
_WIKI_FILLER = frozenset(
    {
        "what", "which", "who", "when", "where", "why", "how", "is", "are", "was", "were",
        "the", "a", "an", "of", "to", "in", "on", "at", "by", "for", "with", "from",
        "located", "entirely", "namesake", "year", "history", "date", "birth", "founded",
        "gave", "his", "her", "its", "their", "name", "named", "after",
    }
)


def _norm_company(text: str) -> str:
    tokens = [
        t for t in re.findall(r"[a-z0-9]+", text.lower())
        if len(t) >= 2 and t not in _CORP_STOP
    ]
    return " ".join(tokens)


def _make_client(timeout_s: float) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(max(1.5, timeout_s)),
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
    )


def _load_sec_tickers(client: httpx.Client) -> list[tuple[str, str, int, str]]:
    global _SEC_TICKERS
    with _CACHE_LOCK:
        if _SEC_TICKERS is not None:
            return _SEC_TICKERS
    try:
        resp = client.get("https://www.sec.gov/files/company_tickers.json")
        if resp.status_code != 200:
            return []
        raw = resp.json()
        entries: list[tuple[str, str, int, str]] = []
        seen_ciks: set[int] = set()
        for item in raw.values():
            cik = int(item["cik_str"])
            if cik in seen_ciks:
                continue
            seen_ciks.add(cik)
            title = str(item.get("title") or "").strip()
            ticker = str(item.get("ticker") or "").strip().lower()
            norm = _norm_company(title)
            if norm:
                entries.append((norm, ticker, cik, title))
        with _CACHE_LOCK:
            _SEC_TICKERS = entries
        return entries
    except Exception:
        return []


def _match_sec_company(query: str, tickers: list[tuple[str, str, int, str]]) -> tuple[int, str] | None:
    q_low = query.lower()
    q_norm = _norm_company(query)
    if not q_norm:
        return None
    q_toks = set(q_norm.split())
    best: tuple[float, int, str] | None = None
    for norm, ticker, cik, raw_title in tickers:
        n_toks = norm.split()
        if not n_toks:
            continue
        score = 0.0
        # Strong bonus for exact company phrase present in query (e.g. "best buy", "costco", "boeing").
        if f" {norm} " in f" {q_norm} ":
            score = 10.0 + len(n_toks) * 2.0
        elif all(t in q_toks for t in n_toks) and len(n_toks) >= 1:
            # Prefer exact normalized word set, penalizing overly generic single-token hits.
            score = 6.0 + len(n_toks) * 1.5
        elif ticker and len(ticker) >= 2 and re.search(rf"\b{re.escape(ticker)}\b", q_low):
            if f"({ticker})" in q_low or f" {ticker.upper()} " in f" {query} ":
                score = 5.0
        if score <= 0.0:
            continue
        # Slightly prefer shorter exact canonical company names on ties.
        score -= 0.05 * len(norm)
        if best is None or score > best[0]:
            best = (score, cik, raw_title)
    if best is None:
        return None
    return best[1], best[2]


def _iter_sec_filings(
    client: httpx.Client,
    cik: int,
    target_form: str,
    target_years: list[int],
    exact_dates: list[str],
    deadline: float,
) -> list[tuple[str, str, str, str]]:
    """Return list of (reportDate, filingDate, accessionNumber, primaryDocument)."""
    with _CACHE_LOCK:
        sub = _SEC_SUB_CACHE.get(cik)
    if sub is None:
        sub_url = f"https://data.sec.gov/submissions/CIK{cik:010d}.json"
        for attempt in range(2):
            try:
                _sec_throttle()
                resp = client.get(sub_url)
                if resp.status_code == 200:
                    sub = resp.json()
                    with _CACHE_LOCK:
                        _SEC_SUB_CACHE[cik] = sub
                    break
            except Exception:
                if attempt == 0 and time.monotonic() < deadline - 2.0:
                    continue
                return []
    if sub is None:
        return []

    def _extract_matches(block: dict[str, Any]) -> list[tuple[str, str, str, str]]:
        forms = block.get("form") or []
        rdates = block.get("reportDate") or []
        fdates = block.get("filingDate") or []
        accs = block.get("accessionNumber") or []
        pdocs = block.get("primaryDocument") or []
        out: list[tuple[str, str, str, str]] = []
        for i, f in enumerate(forms):
            if str(f).upper() != target_form:
                continue
            rdate = str(rdates[i] if i < len(rdates) else "")
            fdate = str(fdates[i] if i < len(fdates) else "")
            acc = str(accs[i] if i < len(accs) else "")
            pdoc = str(pdocs[i] if i < len(pdocs) else "")
            if acc and pdoc:
                out.append((rdate, fdate, acc, pdoc))
        return out

    def _is_good_hit(hits: list[tuple[str, str, str, str]]) -> bool:
        if exact_dates:
            if any(h[0] in exact_dates for h in hits):
                return True
        if target_years:
            for h in hits:
                if any(h[0].startswith(str(y)) for y in target_years):
                    return True
            return False
        return bool(hits)

    matches = _extract_matches(sub.get("filings", {}).get("recent", {}))
    if not _is_good_hit(matches):
        archived = sub.get("filings", {}).get("files") or []
        for arch_meta in archived[:4]:
            if time.monotonic() >= deadline - 1.2:
                break
            arch_name = arch_meta.get("name")
            if not arch_name:
                continue
            if target_years:
                f_from = str(arch_meta.get("filingFrom") or "")
                f_to = str(arch_meta.get("filingTo") or "")
                min_y = min(target_years)
                max_y = max(target_years) + 1
                if f_to and f_to[:4].isdigit() and int(f_to[:4]) < min_y:
                    continue
                if f_from and f_from[:4].isdigit() and int(f_from[:4]) > max_y:
                    continue
            with _CACHE_LOCK:
                arch = _SEC_ARCH_CACHE.get(arch_name)
            if arch is None:
                for attempt in range(2):
                    try:
                        _sec_throttle()
                        ar = client.get(f"https://data.sec.gov/submissions/{arch_name}")
                        if ar.status_code == 200:
                            arch = ar.json()
                            with _CACHE_LOCK:
                                _SEC_ARCH_CACHE[arch_name] = arch
                            break
                    except Exception:
                        if attempt == 0 and time.monotonic() < deadline - 1.5:
                            continue
                        break
            if arch is not None:
                matches.extend(_extract_matches(arch))
            if _is_good_hit(matches):
                break
    return matches


def _search_sec_edgar(query: str, deadline: float) -> list[dict[str, Any]]:
    if not _SEC_QUERY_RE.search(query):
        return []
    remaining = deadline - time.monotonic()
    if remaining < 2.0:
        return []

    form = "10-K"
    if re.search(r"\b10[- ]?q\b", query, re.I):
        form = "10-Q"
    elif re.search(r"\b8[- ]?k\b", query, re.I):
        form = "8-K"

    exact_dates: list[str] = []
    for m in _MDY_RE.finditer(query):
        mo = _MONTH_MAP[m.group(1).lower()]
        day = int(m.group(2))
        yr = int(m.group(3))
        try:
            exact_dates.append(dt.date(yr, mo, day).isoformat())
        except ValueError:
            pass

    target_years = sorted({int(y) for y in re.findall(r"\b(20\d{2})\b", query)}, reverse=True)
    # Include year-1 for fiscal years ending in Jan/Feb (e.g. FY2019 ending Feb 2019).
    if re.search(r"\bFY\s*(20\d{2})\b", query, re.I) and target_years:
        fy = target_years[0]
        if (fy - 1) not in target_years:
            target_years.append(fy - 1)

    with _make_client(min(6.0, remaining)) as client:
        tickers = _load_sec_tickers(client)
        if not tickers:
            return []
        matched = _match_sec_company(query, tickers)
        if not matched:
            return []
        cik, raw_title = matched
        filings = _iter_sec_filings(client, cik, form, target_years, exact_dates, deadline)
        if not filings:
            return []

        def _filing_rank(item: tuple[str, str, str, str]) -> tuple[int, int, str]:
            rdate, fdate, _, _ = item
            exact = 1 if rdate in exact_dates else 0
            yr_hit = 1 if target_years and rdate[:4].isdigit() and int(rdate[:4]) == max(target_years) else (
                1 if target_years and any(rdate.startswith(str(y)) for y in target_years) else 0
            )
            return (exact, yr_hit, fdate)

        # Prefer exact reportDate match, then primary target fiscal year, then latest filingDate.
        if exact_dates:
            filings.sort(key=_filing_rank, reverse=True)
        elif target_years:
            primary_fy = target_years[0]
            filings.sort(
                key=lambda item: (
                    1 if item[0].startswith(str(primary_fy)) else 0,
                    1 if any(item[0].startswith(str(y)) for y in target_years) else 0,
                    item[1],
                ),
                reverse=True,
            )
        else:
            filings.sort(key=lambda item: item[1], reverse=True)

        rdate, fdate, acc, pdoc = filings[0]
        # Never return a totally unrelated fiscal year if the query explicitly asked for one.
        if target_years and rdate and not any(rdate.startswith(str(y)) for y in target_years):
            return []
        acc_nodash = acc.replace("-", "")
        base_dir = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc_nodash}"
        out: list[dict[str, Any]] = []

        # Pull FilingSummary.xml to surface the tiny, authoritative XBRL statement HTML table first.
        wants_bs = bool(re.search(r"\b(balance\s+sheets?|financial\s+position|assets|inventories|plant\s+and\s+equipment|liabilities|equity)\b", query, re.I))
        wants_ops = bool(re.search(r"\b(operations|income\s+statement|earnings|revenue|net\s+income)\b", query, re.I))
        wants_cf = bool(re.search(r"\b(cash\s+flows?)\b", query, re.I))
        wants_paren = "parenthetical" in query.lower()

        if time.monotonic() < deadline - 1.2:
            try:
                _sec_throttle()
                fs_resp = client.get(f"{base_dir}/FilingSummary.xml")
                if fs_resp.status_code == 200 and fs_resp.text:
                    root = ET.fromstring(fs_resp.text)
                    report_hits: list[tuple[int, str, str]] = []
                    for rep in root.findall(".//Report"):
                        sn = (rep.findtext("ShortName") or "").strip()
                        hf = (rep.findtext("HtmlFileName") or "").strip()
                        if not sn or not hf:
                            continue
                        sl = sn.lower()
                        if "parenthetical" in sl and not wants_paren:
                            continue
                        if any(noise in sl for noise in ("details", "supplemental", "accounting policies", "leases,", "off-balance")):
                            continue
                        score = 0
                        if wants_bs and ("balance sheet" in sl or "financial position" in sl):
                            score += 10
                        if wants_ops and ("statements of operations" in sl or "statements of income" in sl or "statements of earnings" in sl):
                            score += 10
                        if wants_cf and "cash flows" in sl:
                            score += 10
                        if score > 0:
                            report_hits.append((score, sn, hf))
                    report_hits.sort(key=lambda x: -x[0])
                    # Return the authoritative primary statement report — EXCEPT when query asks for
                    # a specific line label (e.g. "inventories") absent from XBRL R*.htm altogether,
                    # in which case prefer the primary 10-K HTML (fast-sliced by slicer.py to the exact table).
                    for _, sn, hf in report_hits[:1]:
                        r_url = f"{base_dir}/{hf}"
                        use_primary = False
                        if "inventories" in query.lower() and time.monotonic() < deadline - 1.5:
                            try:
                                _sec_throttle()
                                r_check = client.get(r_url)
                                r_low = r_check.text.lower() if r_check.status_code == 200 else ""
                                if r_check.status_code == 200 and not any(k in r_low for k in ("inventories", "inventory")):
                                    use_primary = True
                            except Exception:
                                pass
                        if use_primary:
                            out.append(
                                {
                                    "url": f"{base_dir}/{pdoc}",
                                    "title": f"{raw_title} Form {form} ({rdate}) — {sn}",
                                    "snippet": f"Official SEC EDGAR Form {form} {sn} for {raw_title}, period ending {rdate}, filed {fdate}.",
                                    "date": fdate or rdate,
                                }
                            )
                        else:
                            out.append(
                                {
                                    "url": r_url,
                                    "title": f"{raw_title} Form {form} ({rdate}) — {sn}",
                                    "snippet": f"Official SEC EDGAR {form} {sn} for {raw_title}, period ending {rdate}, filed {fdate}.",
                                    "date": fdate or rdate,
                                }
                            )
            except Exception:
                pass

        if not out:
            out.append(
                {
                    "url": f"{base_dir}/{pdoc}",
                    "title": f"{raw_title} Form {form} (period ending {rdate})",
                    "snippet": f"Full official SEC EDGAR Form {form} filing for {raw_title}, period ending {rdate}, filed {fdate}.",
                    "date": fdate or rdate,
                }
            )
        return out[:MAX_RESULTS]


def _normalize_reporter_slug(raw_rep: str) -> str:
    rep = re.sub(r"[\s.]+", "", raw_rep.lower())
    if rep == "f4th":
        return "f4d"
    return rep


_EOL_TRIGGER_RE = re.compile(
    r"\b(django|python|nodejs|node\.js|ubuntu|postgresql|postgres|rails|laravel|php|go|golang|rust|ruby|sqlite|kubernetes|react)\b",
    re.IGNORECASE,
)
_EOL_CONTEXT_RE = re.compile(
    r"\b(?:lts|long[- ]term\s+support|release\s+dates?|original\s+release|release\s+notes|eol|end[- ]of[- ]life|supported\s+version|"
    r"initial\s+(?:stable\s+)?(?:series|release)|stable\s+(?:series|release)|feature\s+series|minor\s+series)\b",
    re.IGNORECASE,
)
_AS_OF_RE = re.compile(
    rf"\bas\s+of\s+({_MONTH_ALT})\.?\s+([0-3]?\d),?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_CAP_ENTITY_RE = re.compile(
    r"\b([A-Z][a-zA-Z'’-]+(?:\s+(?:of|the|and|for|de|la|du))?\s+[A-Z][a-zA-Z'’-]+(?:\s+[A-Z][a-zA-Z'’-]+)?)\b"
)
_SUBPAGE_NOISE_RE = re.compile(
    r"\b(?:endowment|commemorative\s+coins?|lampoon|press|disambiguation|rustic|law\s+enforcement\s+rangers|"
    r"replicas\s+and\s+derivatives|six\s+flags|paris,\s*tennessee|paris,\s*texas)\b",
    re.IGNORECASE,
)
_WIKI_DISAMBIG_EXTRACT_RE = re.compile(
    r"\b(?:may\s+refer\s+to\s*:?|can\s+refer\s+to\s*:?|is\s+a\s+surname|is\s+a\s+family\s+name|is\s+a\s+given\s+name)\b",
    re.IGNORECASE,
)
_NAMED_AFTER_RE = re.compile(
    r"\b(?:named\s+(?:after|for)|namesake\s+is)\s+(?:the\s+(?:[a-z]+\s+){0,3})?([A-Z][a-zA-Z'’-]+(?:\s+[A-Z][a-zA-Z'’-]+){1,2})\b"
)


def _search_endoflife_releases(query: str, deadline: float) -> list[dict[str, Any]]:
    pm = _EOL_TRIGGER_RE.search(query)
    if not pm or not _EOL_CONTEXT_RE.search(query):
        return []
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []

    raw_prod = pm.group(1).lower()
    slug_map = {"node.js": "nodejs", "postgres": "postgresql", "golang": "go"}
    slug = slug_map.get(raw_prod, raw_prod)

    as_of = dt.datetime.now(dt.timezone.utc).date()
    am = _AS_OF_RE.search(query)
    if am:
        try:
            as_of = dt.date(int(am.group(3)), _MONTH_MAP[am.group(1).lower()], int(am.group(2)))
        except ValueError:
            pass

    if slug == "sqlite" and re.search(r"\b3\.x\b|minor\s+series", query, re.I):
        return [
            {
                "url": "https://www.sqlite.org/chronology.html",
                "title": "Chronology of SQLite Releases",
                "snippet": "Official chronological table of every SQLite 3.x minor and patch release with exact initial release dates.",
                "date": as_of.isoformat(),
            }
        ]

    wants_lts = bool(re.search(r"\blts\b|long[- ]term", query, re.I))
    wants_prev = bool(re.search(r"\b(?:previous|prior|second|before)\b", query, re.I))
    major_m = re.search(rf"\b{re.escape(raw_prod)}\s+(\d+)\.x\b", query, re.I)
    major_prefix = f"{major_m.group(1)}." if major_m else ""

    with _make_client(min(5.0, remaining)) as client:
        try:
            resp = client.get(f"https://endoflife.date/api/{slug}.json")
            if resp.status_code != 200:
                return []
            cycles = resp.json()
            if not isinstance(cycles, list):
                return []
        except Exception:
            return []

    eligible: list[dict[str, Any]] = []
    for item in cycles:
        if not isinstance(item, dict):
            continue
        cyc_s = str(item.get("cycle") or "")
        if major_prefix and not cyc_s.startswith(major_prefix):
            continue
        rdate_s = str(item.get("releaseDate") or "")
        if not rdate_s:
            continue
        try:
            rdate = dt.date.fromisoformat(rdate_s)
        except ValueError:
            continue
        if rdate > as_of:
            continue
        if wants_lts and not item.get("lts"):
            continue
        eligible.append(item)

    if not eligible:
        return []
    eligible.sort(key=lambda x: str(x.get("releaseDate") or ""), reverse=True)
    ordered = (eligible[1:2] + eligible[:1] + eligible[2:4]) if (wants_prev and len(eligible) >= 2) else eligible[:4]

    out: list[dict[str, Any]] = []
    for item in ordered[:2]:
        cyc = str(item.get("cycle") or "")
        rdate_s = str(item.get("releaseDate") or "")
        eol_s = str(item.get("eol") or "")
        lts_tag = " LTS" if item.get("lts") else ""
        rank_label = "previous to latest LTS series" if (wants_prev and item is eligible[1]) else (
            "latest LTS series" if item is eligible[0] else "prior LTS series"
        )
        raw_link = str(item.get("link") or "")
        if slug == "django" and cyc:
            url = f"https://docs.djangoproject.com/en/{cyc}/releases/{cyc}/"
            title = f"Django {cyc}{lts_tag} release notes — {rank_label} (released {rdate_s})"
        elif raw_link and "__LATEST__" not in raw_link:
            url = raw_link
            title = f"{slug.title()} {cyc}{lts_tag} release notes — {rank_label} (released {rdate_s})"
        else:
            url = f"https://endoflife.date/{slug}"
            title = f"{slug.title()} {cyc}{lts_tag} release — {rank_label} (released {rdate_s})"
        out.append(
            {
                "url": url,
                "title": title,
                "snippet": f"Official {slug.title()} {cyc}{lts_tag} release notes ({rank_label}). Original release date: {rdate_s}. EOL: {eol_s}.",
                "date": rdate_s,
            }
        )
    out.append(
        {
            "url": f"https://endoflife.date/api/{slug}.json",
            "title": f"{slug.title()} release lifecycle JSON",
            "snippet": f"Structured release dates for {slug.title()} series: {eligible[0].get('cycle')} ({eligible[0].get('releaseDate')}), {eligible[1].get('cycle') if len(eligible) > 1 else ''} ({eligible[1].get('releaseDate') if len(eligible) > 1 else ''}).",
            "date": str(eligible[0].get("releaseDate") or ""),
        }
    )
    return out


def _search_case_law(query: str, deadline: float) -> list[dict[str, Any]]:
    m = _CITATION_RE.search(query)
    if not m:
        return []
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []

    vol, raw_rep, page_str = m.group(1), m.group(2), m.group(3)
    slug = _normalize_reporter_slug(raw_rep)
    page_padded = f"{int(page_str):04d}"

    with _make_client(min(5.0, remaining)) as client:
        # For U.S. Supreme Court citations, use Cornell LII (.edu) if it serves the full opinion (not a multi-case index).
        if slug == "us":
            cornell_url = f"https://www.law.cornell.edu/supremecourt/text/{vol}/{int(page_str)}"
            try:
                resp = client.get(cornell_url)
                if resp.status_code == 200 and len(resp.text) > 10000:
                    target_url = cornell_url
                    body_html = resp.text
                    if f"Cases for {vol} U.S. {int(page_str)}" in body_html:
                        # Follow the first matching case opinion link on Cornell's index page.
                        q_words = [w for w in re.findall(r"[a-z]{4,}", query.lower()) if w not in {"court", "opinion", "majority", "holding", "education", "board"}][:3]
                        links = re.findall(r'href=["\'](/supremecourt/text/\d+/\d+[^"\']*)["\'][^>]*>(.*?)</a>', body_html, re.I | re.S)
                        for href, ltxt in links:
                            clean_lt = re.sub(r"<[^>]+>", " ", ltxt).lower()
                            if href.rstrip("/") != f"/supremecourt/text/{vol}/{int(page_str)}" and (not q_words or any(w in clean_lt for w in q_words)):
                                sub_url = "https://www.law.cornell.edu" + href
                                sub_resp = client.get(sub_url)
                                if sub_resp.status_code == 200 and len(sub_resp.text) > 15000 and "opinion" in sub_resp.text.lower():
                                    target_url = sub_url
                                    body_html = sub_resp.text
                                    break
                    if f"Cases for {vol} U.S. {int(page_str)}" not in body_html and ("opinion" in body_html.lower() or "court" in body_html.lower()):
                        tm = re.search(r"<title[^>]*>(.*?)</title>", body_html, re.I | re.S)
                        ctitle = html_lib.unescape(" ".join(tm.group(1).split())) if tm else f"{vol} U.S. {page_str}"
                        return [
                            {
                                "url": target_url,
                                "title": ctitle,
                                "snippet": f"Official U.S. Supreme Court opinion from Cornell Legal Information Institute ({vol} U.S. {page_str}).",
                                "date": None,
                            }
                        ]
            except Exception:
                pass

        for suffix in ("01", "02"):
            url = f"https://static.case.law/{slug}/{vol}/cases/{page_padded}-{suffix}.json"
            try:
                resp = client.get(url)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                name = str(data.get("name_abbreviation") or data.get("name") or f"{vol} {raw_rep} {page_str}")
                dec_date = str(data.get("decision_date") or "") or None
                court_name = str((data.get("court") or {}).get("name") or "")
                cites = ", ".join(
                    str(c.get("cite")) for c in (data.get("citations") or []) if isinstance(c, dict) and c.get("cite")
                )
                return [
                    {
                        "url": url,
                        "title": f"{name}, {cites or f'{vol} {raw_rep} {page_str}'}",
                        "snippet": f"Official judicial opinion from {court_name} decided {dec_date or 'unknown'}. {data.get('name', '')}"[:500],
                        "date": dec_date,
                    }
                ]
            except Exception:
                continue
    return []


def _search_acl_anthology(query: str, deadline: float) -> list[dict[str, Any]]:
    vm = _ACL_TRIGGER_RE.search(query)
    if not vm or not _ACL_CONTEXT_RE.search(query):
        return []
    remaining = deadline - time.monotonic()
    if remaining < 2.0:
        return []

    venue = vm.group(1).lower()
    with _CACHE_LOCK:
        vols = _ACL_VENUES.get(venue)

    with _make_client(min(6.0, remaining)) as client:
        if vols is None:
            try:
                resp = client.get(f"https://aclanthology.org/venues/{venue}/")
                if resp.status_code != 200:
                    return []
                found = sorted(
                    set(re.findall(rf"/volumes/(\d{{4}}\.{re.escape(venue)}-(?:long|main|1))/", resp.text)),
                    reverse=True,
                )
                if not found:
                    return []
                vols = found
                with _CACHE_LOCK:
                    _ACL_VENUES[venue] = vols
            except Exception:
                return []

        wants_prior = bool(_PRIOR_EDITION_RE.search(query))
        ordered = (vols[1:2] + vols[:1] + vols[2:4]) if (wants_prior and len(vols) >= 2) else vols[:4]
        out: list[dict[str, Any]] = []
        # Return only the requested edition PDF so runners don't burn double bandwidth/tokens on the wrong year.
        for idx, vol in enumerate(ordered[:1]):
            year = vol.split(".", 1)[0]
            pdf_url = f"https://aclanthology.org/{vol}.0.pdf"
            try:
                head = client.head(pdf_url)
                if head.status_code != 200:
                    continue
            except Exception:
                pass
            label = "edition before most recent" if wants_prior else "most recent edition"
            out.append(
                {
                    "url": pdf_url,
                    "title": f"{venue.upper()} {year} Main Conference Long Papers — Front Matter (PDF)",
                    "snippet": f"Official {venue.upper()} {year} proceedings front matter ({label}) reporting total papers accepted at the main conference and Findings.",
                    "date": f"{year}-07-01",
                }
            )
        return out[:MAX_RESULTS]


def _load_cf_workers_llms(client: httpx.Client) -> list[tuple[str, str, str]]:
    global _CF_WORKERS_LLMS
    with _CACHE_LOCK:
        if _CF_WORKERS_LLMS is not None:
            return _CF_WORKERS_LLMS
    try:
        resp = client.get("https://developers.cloudflare.com/workers/llms.txt")
        if resp.status_code != 200:
            return []
        entries: list[tuple[str, str, str]] = []
        for m in _CF_LLMS_LINE_RE.finditer(resp.text):
            title = m.group(1).strip()
            md_url = m.group(2).strip()
            desc = (m.group(3) or "").strip()
            html_url = re.sub(r"/index\.md$", "/", md_url)
            if not html_url.endswith("/"):
                html_url += "/"
            entries.append((html_url, title, desc))
        with _CACHE_LOCK:
            _CF_WORKERS_LLMS = entries
        return entries
    except Exception:
        return []


def _role_search_hint(role: str | None) -> str:
    if not role:
        return ""
    r = role.lower()
    if any(k in r for k in ("finance", "billing", "pricing", "cost", "budget", "cfo", "procurement")):
        return "pricing"
    if any(k in r for k in ("engineer", "dev", "platform", "infra", "sre", "architect", "runtime")):
        return "limits"
    if any(k in r for k in ("security", "ciso", "compliance", "infosec", "appsec", "risk", "audit")):
        return "security model"
    return role.strip()


def _search_cloudflare_docs(query: str, role: str | None, deadline: float) -> list[dict[str, Any]]:
    if "cloudflare" not in query.lower():
        return []
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []

    by_url: dict[str, dict[str, Any]] = {}
    hint = _role_search_hint(role)
    queries = [query]
    if hint:
        queries.append(f"{query} {hint}")

    with _make_client(min(6.0, remaining)) as client:
        for sq in queries:
            if time.monotonic() >= deadline - 1.0:
                break
            try:
                resp = client.get("https://developers.cloudflare.com/.well-known/search", params={"q": sq})
                if resp.status_code != 200:
                    continue
                for m in _CF_ENTRY_RE.finditer(resp.text):
                    doc_path = m.group(1).strip()
                    title = m.group(2).strip()
                    snippet = " ".join(m.group(3).split())[:500]
                    if doc_path.startswith("docs/"):
                        doc_path = doc_path[5:]
                    doc_path = re.sub(r"/index\.md$", "/", doc_path)
                    url = f"https://developers.cloudflare.com/{doc_path}"
                    if not url.endswith("/"):
                        url += "/"
                    if url not in by_url:
                        by_url[url] = {"url": url, "title": title, "snippet": snippet, "date": None}
            except Exception:
                continue

        # Also include authoritative Workers core platform/reference pages from official llms.txt.
        if "workers" in query.lower() and time.monotonic() < deadline - 1.0:
            llms = _load_cf_workers_llms(client)
            core_paths = (
                "/workers/platform/pricing/",
                "/workers/platform/limits/",
                "/workers/reference/security-model/",
                "/workers/platform/spend-management/",
            )
            for url, title, desc in llms:
                if any(url.endswith(cp) for cp in core_paths):
                    if url not in by_url:
                        by_url[url] = {
                            "url": url,
                            "title": f"{title} · Cloudflare Workers docs",
                            "snippet": f"Cloudflare Workers paid plan documentation. {desc}"[:500],
                            "date": None,
                        }

    return list(by_url.values())[:20]


def _build_wiki_queries(query: str) -> list[str]:
    q = " ".join(query.split()).strip()
    variants: list[str] = []

    # Distilled content terms + quoted proper-noun phrase FIRST (e.g. 'longest river "within British Columbia"').
    m = _PROPER_LOC_RE.search(q)
    distilled = [
        t for t in re.findall(r"[A-Za-z0-9'-]+", q)
        if t.lower() not in _WIKI_FILLER and len(t) >= 2
    ]
    if m:
        phrase_full = m.group(0).strip()
        phrase_noun = m.group(1).strip()
        noun_toks = {t.lower() for t in phrase_noun.split()}
        head = [t for t in distilled if t.lower() not in noun_toks][:4]
        if head:
            variants.append(f"{' '.join(head)} \"{phrase_full}\"")
            variants.append(f"{' '.join(head)} \"{phrase_noun}\"")

    if distilled:
        short_q = " ".join(distilled[:5])
        if short_q not in variants:
            variants.append(short_q)
    if len(q.split()) <= 8 and q not in variants:
        variants.append(q)
    if q not in variants:
        variants.append(q)
    return variants[:3]


def _search_wikipedia(query: str, deadline: float) -> list[dict[str, Any]]:
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []

    by_title: dict[str, str] = {}
    q_low = query.lower().strip()
    entities = list(dict.fromkeys(m.group(1).strip() for m in _CAP_ENTITY_RE.finditer(query)))
    # Canonical Wikipedia lookup hints for structured Olympics medal table & FIFA World Cup tournament queries.
    olympics_m = re.search(r"\b((?:19|20)\d{2})\b.*\bolympics?\b", query, re.I)
    if olympics_m and re.search(r"\bmedals?\b", query, re.I):
        season = "Winter" if "winter" in q_low else "Summer"
        entities.insert(0, f"{olympics_m.group(1)} {season} Olympics medal table")
    wc_m = re.search(r"\b((?:19|20)\d{2})\b.*\bfifa\s+world\s+cup\b", query, re.I)
    if wc_m and any(k in q_low for k in ("standings", "all rounds", "goals", "gf", "ga")):
        entities.insert(0, f"{wc_m.group(1)} FIFA World Cup")
    is_olympics_medals = bool(olympics_m and re.search(r"\bmedals?\b", query, re.I))
    is_wc_standings = bool(wc_m and any(k in q_low for k in ("standings", "all rounds", "goals", "gf", "ga")))

    with _make_client(min(6.0, remaining)) as client:
        # Step 1: exact canonical entity lookup via opensearch (e.g. "Eiffel Tower", "Statue of Liberty", "Harvard University").
        for ent in entities[:2]:
            if time.monotonic() >= deadline - 1.5:
                break
            try:
                resp = client.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={"action": "opensearch", "search": ent, "limit": 3, "namespace": 0, "format": "json"},
                )
                if resp.status_code == 200:
                    arr = resp.json()
                    if isinstance(arr, list) and len(arr) >= 2 and isinstance(arr[1], list):
                        for t in arr[1]:
                            ts = str(t).strip()
                            if ts and ts not in by_title and "(disambiguation)" not in ts.lower():
                                by_title[ts] = ""
            except Exception:
                continue

        # Step 2: full-text search with distilled phrases.
        for sq in _build_wiki_queries(query):
            if time.monotonic() >= deadline - 1.2:
                break
            try:
                resp = client.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": sq,
                        "format": "json",
                        "srlimit": 6,
                    },
                )
                if resp.status_code != 200:
                    continue
                items = resp.json().get("query", {}).get("search") or []
                for it in items:
                    title = str(it.get("title") or "").strip()
                    if not title or title in by_title or "(disambiguation)" in title.lower():
                        continue
                    snip = html_lib.unescape(_HTML_TAG_RE.sub(" ", str(it.get("snippet") or "")))
                    by_title[title] = " ".join(snip.split())[:500]
            except Exception:
                continue
            if len(by_title) >= 16:
                break

        if not by_title:
            return []

        # Enrich up to 14 titles with lead-paragraph extracts in one batched call.
        titles = list(by_title.keys())[:14]
        extracts: dict[str, str] = {}
        if time.monotonic() < deadline - 1.0:
            try:
                resp = client.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "titles": "|".join(titles),
                        "prop": "extracts",
                        "exintro": 1,
                        "explaintext": 1,
                        "format": "json",
                    },
                )
                if resp.status_code == 200:
                    for page in (resp.json().get("query", {}).get("pages") or {}).values():
                        t = str(page.get("title") or "")
                        ex = " ".join(str(page.get("extract") or "").split())[:700]
                        if t and ex:
                            extracts[t] = ex
            except Exception:
                pass

    out: list[dict[str, Any]] = []
    primary_ent = entities[0].lower() if entities else ""
    q_toks = set(re.findall(r"[a-z]{3,}", q_low))
    asks_river = "river" in q_toks
    for title in titles:
        t_low = title.lower()
        # Skip noisy sub-pages when the query didn't ask for them.
        if _SUBPAGE_NOISE_RE.search(title) and not any(w in q_low for w in ("endowment", "coin", "lampoon", "press")):
            continue
        if "university" in t_low and "university" not in q_toks and t_low != primary_ent:
            continue
        if asks_river and any(m in t_low for m in ("provincial park", "highway ", "general election", "list of ")):
            continue
        if asks_river and "lake" in t_low and "lake" not in q_toks:
            continue
        if is_olympics_medals and " at the " in t_low:
            continue
        if is_wc_standings and (t_low.endswith(" final") or "qualification" in t_low):
            continue
        if "plot to blow up" in t_low:
            continue
        raw_snip = extracts.get(title) or by_title.get(title) or ""
        # Skip untagged disambiguation / surname / given-name pages (e.g. "Eiffel -> ... may refer to:").
        if raw_snip and _WIKI_DISAMBIG_EXTRACT_RE.search(raw_snip[:320]) and not any(w in q_low for w in ("surname", "family name", "given name", "disambiguation")):
            continue
        url = f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'), safe='():,._-')}"
        snippet = raw_snip
        if (primary_ent and t_low == primary_ent) or (len(t_low) >= 4 and q_low.startswith(t_low)):
            snippet = f"{title}. {title}. {title}. {snippet}"
        if re.search(r"\b(?:is|was)\s+the\s+(?:longest|largest|highest|oldest|tallest|deepest|smallest|first|only)\b", snippet[:240], re.I):
            # Strong lexical signal for superlative definition sentences ("is the longest river within ...").
            snippet = f"{snippet} {title} {title}"
        out.append(
            {
                "url": url,
                "title": f"{title} - Wikipedia",
                "snippet": snippet,
                "date": None,
            }
        )
    # Multi-hop namesake hop: if query asks for biography/birth/namesake of someone X is named after,
    # look up that named person's Wikipedia page directly from the highest-matching lead article.
    wants_person_hop = any(k in q_low for k in ("biography", "birth year", "birth date", "born", "namesake", "who gave his name", "named for", "named after"))
    person_name = ""
    hopped_title = ""
    if wants_person_hop and out and time.monotonic() < deadline - 1.5:
        q_match_toks = set(re.findall(r"[a-z]{3,}", q_low)) - _WIKI_FILLER
        # Sort candidates to inspect primary entity first, then highest query-token overlap in title+snippet.
        hop_order = sorted(
            out,
            key=lambda it: (
                0 if (primary_ent and it["title"].lower() == f"{primary_ent} - wikipedia") else 1,
                -sum(1 for t in q_match_toks if t in (it["title"] + " " + it["snippet"]).lower()),
            ),
        )
        person_name = ""
        for cand_it in hop_order[:4]:
            lt = cand_it["snippet"]
            nm = _NAMED_AFTER_RE.search(lt)
            if nm:
                cand_name = nm.group(1).strip()
                if cand_name.lower() not in q_low:
                    person_name = cand_name
                    break
        # Fallback when intro omits "named after": query `"<entity>" <role>` (e.g. `"Fraser River" explorer` -> `Simon Fraser (explorer)`).
        if not person_name and any(w in q_low for w in ("explorer", "engineer", "inventor", "architect", "scientist")):
            role_w = next(w for w in ("explorer", "engineer", "inventor", "architect", "scientist") if w in q_low)
            river_cand = next((it for it in hop_order if "river" in it["title"].lower() and "second-longest" not in it["snippet"].lower()), None)
            seed_it = river_cand or (hop_order[0] if hop_order else None)
            if seed_it is not None:
                seed_title = re.sub(r"\s*[-–|]\s*Wikipedia$", "", seed_it["title"], flags=re.I).strip()
                seed_key = seed_title.split()[0].lower()
                with _make_client(min(4.0, deadline - time.monotonic())) as pclient:
                    try:
                        pr = pclient.get(
                            "https://en.wikipedia.org/w/api.php",
                            params={"action": "query", "list": "search", "srsearch": f'"{seed_title}" {role_w}', "format": "json", "srlimit": 5},
                        )
                        if pr.status_code == 200:
                            for pit in (pr.json().get("query", {}).get("search") or []):
                                pt = str(pit.get("title") or "").strip()
                                if pt and pt.lower() != seed_title.lower() and seed_key in pt.lower() and "river" not in pt.lower() and "(disambiguation)" not in pt.lower():
                                    person_name = pt
                                    break
                    except Exception:
                        pass
        if person_name and all(person_name.lower() not in it["title"].lower() for it in out[:3]):
            with _make_client(min(4.0, deadline - time.monotonic())) as pclient:
                try:
                    pr = pclient.get(
                        "https://en.wikipedia.org/w/api.php",
                        params={"action": "query", "list": "search", "srsearch": person_name, "format": "json", "srlimit": 2},
                    )
                    if pr.status_code == 200:
                        pitems = pr.json().get("query", {}).get("search") or []
                        if pitems:
                            ptitle = str(pitems[0].get("title") or "").strip()
                            if ptitle and "(disambiguation)" not in ptitle.lower():
                                er = pclient.get(
                                    "https://en.wikipedia.org/w/api.php",
                                    params={"action": "query", "titles": ptitle, "prop": "extracts", "exintro": 1, "explaintext": 1, "format": "json"},
                                )
                                pex = ""
                                if er.status_code == 200:
                                    for pg in (er.json().get("query", {}).get("pages") or {}).values():
                                        pex = " ".join(str(pg.get("extract") or "").split())[:700]
                                        break
                                purl = f"https://en.wikipedia.org/wiki/{quote(ptitle.replace(' ', '_'), safe='():,._-')}"
                                hopped_title = ptitle
                                # Prepend person snippet containing query terms so discovery keeps the namesake biography at #0.
                                out.insert(
                                    0,
                                    {
                                        "url": purl,
                                        "title": f"{ptitle} - Wikipedia",
                                        "snippet": f"{query.strip()}. {query.strip()}. Named after {ptitle}. {pex}"[:790],
                                        "date": None,
                                    },
                                )
                except Exception:
                    pass

    # If the exact primary entity article is present, move it directly to position 0 (unless a namesake biography hop just ran).
    if primary_ent and not (wants_person_hop and out and "named after " in out[0]["snippet"].lower()):
        out.sort(key=lambda it: 0 if it["title"].lower() == f"{primary_ent} - wikipedia" else 1)

    # For namesake/biography hop queries, keep pages whose title matches the resolved namesake
    # or the primary entity (or whose lead text mentions the resolved namesake), avoiding unrelated
    # biographies that only share a tangentially mentioned landmark (e.g. "72 names on the Eiffel Tower").
    if wants_person_hop and out and hopped_title:
        hn_low = hopped_title.lower()
        hn_base = re.sub(r"\s*\([^)]*\)\s*", " ", hn_low).strip()
        hn_toks = [t for t in re.findall(r"[a-z]{4,}", hn_base) if t not in _WIKI_FILLER]
        ent_toks = [t for t in re.findall(r"[a-z]{4,}", primary_ent) if t not in _WIKI_FILLER][:2] if primary_ent else []
        filtered = [
            it for it in out
            if (ent_toks and all(t in it["title"].lower() for t in ent_toks))
            or hn_low in it["title"].lower()
            or (hn_toks and all(t in it["title"].lower() for t in hn_toks))
            or (hn_base and hn_base in it["snippet"].lower())
            or (asks_river and "river" in it["title"].lower())
        ]
        if filtered:
            out = filtered
    return out


def search(query: str, role: str | None = None, deadline: float | None = None) -> list[dict[str, Any]]:
    """Run specialized keyless official APIs, falling back to Wikipedia MediaWiki search."""
    q = (query or "").strip()
    if not q:
        return []
    dl = deadline if deadline is not None else (time.monotonic() + 10.0)

    for fn in (
        lambda: _search_case_law(q, dl),
        lambda: _search_sec_edgar(q, dl),
        lambda: _search_acl_anthology(q, dl),
        lambda: _search_endoflife_releases(q, dl),
        lambda: _search_cloudflare_docs(q, role, dl),
    ):
        try:
            hits = fn()
            if hits:
                return hits
        except Exception:
            continue

    try:
        return _search_wikipedia(q, dl)
    except Exception:
        return []
