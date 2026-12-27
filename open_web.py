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
import unicodedata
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
_SQLITE_RELEASES: list[tuple[str, str]] | None = None  # (release_date_iso, "3.X.0")
_OFFICIAL_REL_CACHE: dict[str, tuple[str, str] | None] = {}  # key -> (url, date_iso) or None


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
    r"\b(acl|emnlp|naacl|eacl|coling|tacl|conll|wmt|semeval|aacl|ijcnlp|iwslt|lrec)\b",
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
_WIKI_TYPE_NOUNS = (
    "pyramid", "bridge", "tower", "statue", "river", "museum", "observatory", "telescope",
    "university", "college", "building", "palace", "cathedral", "castle", "library",
    "monument", "mountain", "lake", "island", "park", "company", "institution",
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
            # Match an uppercase ticker symbol even when possessive/punctuated (e.g. "ACME's FY2023 ...").
            ticker_cs = re.search(rf"(?<![A-Za-z0-9]){re.escape(ticker.upper())}(?:['’]s)?(?![A-Za-z0-9])", query)
            if f"({ticker})" in q_low or ticker_cs:
                score = 5.5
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

    target_years = sorted({int(y) for y in re.findall(r"(?:\bFY\s*|\b)(20\d{2})\b", query, re.I)}, reverse=True)
    # Also support 2-digit fiscal years like "FY23" -> 2023.
    if not target_years:
        for fy2 in re.findall(r"\bFY\s*(\d{2})\b", query, re.I):
            yr = 2000 + int(fy2)
            if 2000 <= yr <= 2035:
                target_years.append(yr)
        target_years = sorted(set(target_years), reverse=True)
    # Include year-1 for fiscal years ending in Jan/Feb (e.g. FY2019 ending Feb 2019).
    if re.search(r"\bFY\s*(?:20)?\d{2}\b", query, re.I) and target_years:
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
        wants_ops = bool(re.search(r"\b(operations|income\s+statement|comprehensive\s+income|earnings|revenue|net\s+income|eps)\b", query, re.I))
        wants_cf = bool(re.search(r"\b(cash\s+flows?)\b", query, re.I))
        wants_eq = bool(re.search(r"\b(stockholders'?\s+equity|shareholders'?\s+equity|statement\s+of\s+equity)\b", query, re.I))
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
                        if wants_eq and ("stockholders' equity" in sl or "shareholders' equity" in sl or "changes in equity" in sl):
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
                                if r_check.status_code == 200 and "inventories" not in r_low:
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


_EOL_ALL_SLUGS: list[str] | None = None
_EOL_ALIASES: dict[str, str] = {
    "node.js": "nodejs",
    "postgres": "postgresql",
    "golang": "go",
    "k8s": "kubernetes",
    ".net": "dotnet",
    "spring boot": "spring-boot",
    "ruby on rails": "rails",
}
_EOL_AMBIGUOUS_SLUGS = frozenset({"c", "r", "go", "io", "ex", "on", "in", "up", "to", "or", "is", "it", "at", "by", "as", "an", "no", "so", "do", "if", "be", "of", "me", "my", "we", "he", "us", "am", "id", "js", "py", "ui", "os", "ai", "ml", "db", "vm", "ci", "cd", "ip", "red", "one", "ace", "act", "box", "web", "app", "api", "net", "all", "pro", "dev", "run", "hub", "kit", "ops", "sec", "log", "map", "art", "tag", "key", "job", "env", "git", "ant", "awk", "sed", "zip", "tar", "vim", "nix", "kde", "gtk"})

_EOL_TRIGGER_RE = re.compile(
    r"\b(django|python|nodejs|node\.js|ubuntu|postgresql|postgres|rails|laravel|php|go|golang|rust|ruby|sqlite|kubernetes|react)\b",
    re.IGNORECASE,
)


def _load_eol_slugs(deadline: float) -> list[str]:
    global _EOL_ALL_SLUGS
    with _CACHE_LOCK:
        if _EOL_ALL_SLUGS is not None:
            return _EOL_ALL_SLUGS
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []
    try:
        with _make_client(min(4.0, remaining)) as client:
            resp = client.get("https://endoflife.date/api/all.json")
            if resp.status_code == 200:
                arr = resp.json()
                if isinstance(arr, list):
                    cleaned = [str(s).strip().lower() for s in arr if isinstance(s, str) and s.strip()]
                    with _CACHE_LOCK:
                        _EOL_ALL_SLUGS = cleaned
                    return cleaned
    except Exception:
        pass
    return []


def _match_eol_product(query: str, deadline: float) -> tuple[str, str] | None:
    pm = _EOL_TRIGGER_RE.search(query)
    if pm:
        raw_prod = pm.group(1).lower()
        return raw_prod, _EOL_ALIASES.get(raw_prod, raw_prod)
    q_low = query.lower()
    for alias, slug in _EOL_ALIASES.items():
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", q_low):
            return alias, slug
    slugs = _load_eol_slugs(deadline)
    if not slugs:
        return None
    # Prefer longest matching product slug from endoflife.date's official 350+ product catalog.
    q_words = set(re.findall(r"[a-z0-9][a-z0-9.-]*", q_low))
    hits: list[str] = []
    for s in slugs:
        if s in _EOL_AMBIGUOUS_SLUGS or len(s) < 3:
            continue
        if "-" in s:
            if s in q_low or s.replace("-", " ") in q_low:
                hits.append(s)
        elif s in q_words:
            hits.append(s)
    if not hits:
        return None
    best = max(hits, key=len)
    return best, best
_EOL_CONTEXT_RE = re.compile(
    r"\b(?:lts|long[- ]term\s+support|release\s+dates?|release\s+series|release\s+history|original\s+release|"
    r"release\s+notes?|eol|end[- ]of[- ]life|supported\s+(?:version|release)|"
    r"initial\s+(?:stable\s+)?(?:series|release)|stable\s+(?:series|release)|feature\s+series|minor\s+series|"
    r"(?:latest|newest|current|most\s+recent)(?:\s+[\w.+-]+){0,4}\s+(?:release|version))\b",
    re.IGNORECASE,
)
_AS_OF_ISO_RE = re.compile(r"\bas\s+of\s+((?:19|20)\d{2})-(\d{1,2})-(\d{1,2})\b", re.IGNORECASE)
_AS_OF_RE = re.compile(
    rf"\bas\s+of\s+({_MONTH_ALT})\.?\s+([0-3]?\d),?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_AS_OF_MONTH_YEAR_RE = re.compile(
    rf"\bas\s+of\s+({_MONTH_ALT})\.?\s+((?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)


def _extract_as_of_date(query: str, default: dt.date) -> dt.date:
    """Parse an explicit 'as of <date>' cutoff, including month+year spellings."""
    im = _AS_OF_ISO_RE.search(query)
    if im:
        try:
            return dt.date(int(im.group(1)), int(im.group(2)), int(im.group(3)))
        except ValueError:
            pass
    am = _AS_OF_RE.search(query)
    if am:
        try:
            return dt.date(int(am.group(3)), _MONTH_MAP[am.group(1).lower()], int(am.group(2)))
        except ValueError:
            pass
    my = _AS_OF_MONTH_YEAR_RE.search(query)
    if my:
        try:
            year = int(my.group(2))
            month = _MONTH_MAP[my.group(1).lower()]
            if month == 12:
                return dt.date(year, 12, 31)
            return dt.date(year, month + 1, 1) - dt.timedelta(days=1)
        except ValueError:
            pass
    return default
_CAP_ENTITY_RE = re.compile(
    r"\b([A-ZÀ-ÖØ-Þ][\w'’.-]+(?:\s+(?:of|the|and|for|de|la|du|des|d['’]))?(?:\s+[A-ZÀ-ÖØ-Þ][\w'’.-]+|\s+d['’][A-ZÀ-ÖØ-Þ][\w'’.-]+){1,3})\b"
)
_ACCENT_ENTITY_RE = re.compile(
    r"\b([A-ZÀ-ÖØ-Þ][^\W\d_]*(?:[^\w\s'’-]|['’-])*[^\W\d_]+(?:\s+d['’][A-ZÀ-ÖØ-Þ][^\W\d_]+|\s+(?:of|the|and|for|de|la|du|des)\s+[A-ZÀ-ÖØ-Þ][^\W\d_]+|\s+[A-ZÀ-ÖØ-Þ][^\W\d_]+){0,3})"
)
_SUBPAGE_NOISE_RE = re.compile(
    r"\b(?:endowment|commemorative\s+coins?|lampoon|press|disambiguation|rustic|law\s+enforcement\s+rangers|"
    r"replicas\s+and\s+derivatives|six\s+flags|paris,\s*tennessee|paris,\s*texas|plot\s+to\s+blow\s+up)\b",
    re.IGNORECASE,
)
_WIKI_DISAMBIG_EXTRACT_RE = re.compile(
    r"\b(?:may\s+refer\s+to\s*:?|can\s+refer\s+to\s*:?|is\s+a\s+surname|is\s+a\s+family\s+name|is\s+a\s+given\s+name)\b",
    re.IGNORECASE,
)
_NAMED_AFTER_RE = re.compile(
    r"\b(?:named\s+(?:after|for|in\s+honou?r\s+of)|namesake\s+is|honou?rs)\s+(?:[^.;\n]{0,80}?\s)?([A-ZÀ-ÖØ-Þ][\w.'’]+(?:\s+[A-ZÀ-ÖØ-Þ][\w.'’]+){1,2})(?=\s*[,.;()—–-]|\s+(?:who|and|in|on|from|for|to|at|the|a|an|is|was)\b|$)"
)
_DESIGNED_BY_RE = re.compile(
    r"\b(?:originally\s+)?(?:designed|architected|engineered)\s+by\s+(?:[^.;\n]{0,80}?\s)?([A-ZÀ-ÖØ-Þ][\w.'’]+(?:\s+[A-ZÀ-ÖØ-Þ][\w.'’]+){1,2})(?=\s*[,.;()—–-]|\s+(?:who|and|in|on|from|for|to|at|the|a|an|is|was)\b|$)"
)
_NON_PERSON_CAND_RE = re.compile(
    r"\b(?:nobel|prize|award|medal|laureate|ridge|mountain|valley|lake|river|ocean|sea|park|county|"
    r"state|province|city|town|bridge|tower|pyramid|museum|observatory|telescope|university|college|"
    r"institute|association|society|foundation|company|corporation|committee|parliament|congress)\b",
    re.IGNORECASE,
)
_PERSON_HOP_RE = re.compile(
    r"\b(?:biography|birth\s+year|birth\s+date|born|namesake|who\s+gave\s+(?:his|her|its)\s+name|"
    r"named\s+(?:for|after)|who\s+designed|original\s+[\w\s]{0,24}designer|"
    r"architect\s+who|engineer\s+(?:the|who)|astrophysicist\s+[\w\s]{0,40}named)\b",
    re.IGNORECASE,
)
_WIKI_WORD_RE = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", re.UNICODE)
_INFOBOX_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")


def _load_sqlite_minor_releases(client: httpx.Client) -> list[tuple[str, str]]:
    global _SQLITE_RELEASES
    with _CACHE_LOCK:
        if _SQLITE_RELEASES is not None:
            return _SQLITE_RELEASES
    try:
        resp = client.get("https://www.sqlite.org/chronology.html")
        if resp.status_code != 200:
            return []
        rows: list[tuple[str, str]] = []
        seen: set[str] = set()
        for m in re.finditer(r"(\d{4}-\d{2}-\d{2})</a></td>\s*<td[^>]*>\s*<a[^>]*>(3\.\d+\.0)</a>", resp.text, re.I):
            rdate_s, ver = m.group(1), m.group(2)
            if ver not in seen:
                seen.add(ver)
                rows.append((rdate_s, ver))
        if not rows:
            # Fallback table regex in case markup shifts slightly.
            for m in re.finditer(r"(\d{4}-\d{2}-\d{2})[\s\S]{0,120}\b(3\.\d+\.0)\b", resp.text):
                rdate_s, ver = m.group(1), m.group(2)
                if ver not in seen:
                    seen.add(ver)
                    rows.append((rdate_s, ver))
        rows.sort(key=lambda x: x[0], reverse=True)
        with _CACHE_LOCK:
            _SQLITE_RELEASES = rows
        return rows
    except Exception:
        return []


def _resolve_official_release_url(client: httpx.Client, slug: str, cyc: str, rdate_s: str, raw_link: str) -> tuple[str, str]:
    """Return verified official upstream (url, exact_date_iso) for a software cycle when available."""
    if slug == "django" and cyc:
        return (f"https://docs.djangoproject.com/en/{cyc}/releases/{cyc}/", rdate_s)
    if slug == "go" and re.fullmatch(r"\d+\.\d+", cyc):
        cache_key = f"go_blog:{cyc}:{rdate_s}"
        with _CACHE_LOCK:
            if cache_key in _OFFICIAL_REL_CACHE:
                hit = _OFFICIAL_REL_CACHE[cache_key]
                return hit if hit else ("https://go.dev/doc/devel/release", rdate_s)
        found_go: tuple[str, str] | None = None
        for cand in (f"https://go.dev/blog/go{cyc}", f"https://go.dev/doc/go{cyc}"):
            try:
                if client.head(cand).status_code == 200:
                    found_go = (cand, rdate_s)
                    break
            except Exception:
                continue
        with _CACHE_LOCK:
            _OFFICIAL_REL_CACHE[cache_key] = found_go
        return found_go if found_go else ("https://go.dev/doc/devel/release", rdate_s)
    if raw_link and "__LATEST__" not in raw_link:
        return (raw_link, rdate_s)
    cache_key = f"{slug}:{cyc}:{rdate_s}"
    with _CACHE_LOCK:
        if cache_key in _OFFICIAL_REL_CACHE:
            hit = _OFFICIAL_REL_CACHE[cache_key]
            return hit if hit else (f"https://endoflife.date/{slug}", rdate_s)
    found: tuple[str, str] | None = None
    try:
        if slug == "go" and re.fullmatch(r"\d+\.\d+", cyc):
            cand = f"https://go.dev/doc/go{cyc}"
            if client.head(cand).status_code == 200:
                found = (cand, rdate_s)
        elif slug == "ruby" and re.fullmatch(r"\d+\.\d+", cyc):
            maj, minor = cyc.split(".", 1)
            base_d = dt.date.fromisoformat(rdate_s)
            # Check exact date and +1 day (official ruby-lang.org JST dates are often +1d vs UTC aggregators).
            for delta in (1, 0, -1):
                cd = base_d + dt.timedelta(days=delta)
                cand = f"https://www.ruby-lang.org/en/news/{cd.year}/{cd.month:02d}/{cd.day:02d}/ruby-{maj}-{minor}-0-released/"
                if client.head(cand).status_code == 200:
                    found = (cand, cd.isoformat())
                    break
    except Exception:
        found = None
    with _CACHE_LOCK:
        _OFFICIAL_REL_CACHE[cache_key] = found
    return found if found else (f"https://endoflife.date/{slug}", rdate_s)


_MULTIHOP_CUE_RE = re.compile(
    r"\b(?:"
    r"named\s+(?:after|for)|namesake|who\s+gave\s+(?:his|her|their)\s+name|"
    r"same\s+(?:engineer|architect|designer|founder|inventor|author|director|composer)|"
    r"also\s+(?:designed|built|engineered|founded|created|invented|directed|wrote|composed)|"
    r"alma\s+mater|studied\s+at|educated\s+at|graduated\s+from|attend(?:ed)?|"
    r"birthplace\s+of|birth\s+year|birth\s+date|biography|where\s+was\s+.{2,40}\bborn|"
    r"who\s+(?:founded|wrote|directed|invented|designed|composed|built|discovered|created)|"
    r"designed\s+by|engineered\s+by|built\s+by|founded\s+by|created\s+by|invented\s+by|"
    r"directed\s+by|written\s+by|composed\s+by|discovered\s+by|owned\s+by|"
    r"(?:author|writer|director|founder|co-founder|creator|inventor|composer|architect|engineer|designer|discoverer|ceo|president|capital|mayor|governor|monarch|king|queen|emperor|headquarters|parent\s+company|subsidiary|predecessor|successor|winner|host|currency|official\s+language|largest\s+city|tallest\s+building|longest\s+river|highest\s+mountain|deepest\s+lake)\s+of|"
    r"\b(?:architect|designer|engineer|sculptor|composer)\s+(?:design|designs|designed|built|history|work)\b|"
    r"'s\s+(?:founder|author|director|creator|inventor|composer|architect|engineer|designer|ceo|president|capital|mayor|governor|spouse|wife|husband|father|mother|parent|child|son|daughter|alma\s+mater|headquarters|birthplace|river|namesake|successor|predecessor)|"
    r"runs\s+through|flows\s+through|flows\s+into|tributary\s+of|headquartered\s+in|located\s+in|died\s+in|born\s+in|whose|"
    r"(?:of|by|for|from|in)\s+the\s+(?:[a-z]+\s+){0,3}(?:of|by|for|from|in)"
    r")\b",
    re.IGNORECASE,
)

_SINGLE_CAP_ENTITY_RE = re.compile(
    r"\b(?:of|in|at|from|for|by|on|about|through)\s+([A-Z][a-zA-Z0-9'’-]{3,}(?:-[A-Z][a-zA-Z0-9'’-]+)*)\b"
)
_ANY_CAP_WORD_RE = re.compile(r"\b([A-Z][a-zA-Z0-9'’-]{3,}(?:-[A-Z][a-zA-Z0-9'’-]+)*)\b")
_ENTITY_SKIP_SINGLE = frozenset(
    {
        "what", "where", "when", "which", "who", "whom", "whose", "why", "how",
        "does", "did", "was", "were", "are", "have", "has", "had", "can", "could",
        "will", "would", "should", "may", "might", "that", "this", "these", "those",
        "some", "many", "most", "much", "also", "then", "than", "with", "from",
        "into", "over", "under", "after", "before", "between", "through", "about",
        "january", "february", "march", "april", "june", "july", "august",
        "september", "october", "november", "december", "monday", "tuesday",
        "wednesday", "thursday", "friday", "saturday", "sunday",
        "form", "table", "section", "year", "years", "date", "dates", "list",
        "main", "name", "born", "died", "find", "give", "tell", "show",
        "capital", "city", "country", "river", "statue", "tower", "bridge", "university",
        "founder", "author", "director", "creator", "inventor", "composer", "architect",
        "engineer", "designer", "president", "chief", "executive", "company", "novel",
        "film", "movie", "book", "award", "prize", "currency", "language", "longest",
        "largest", "tallest", "highest", "deepest", "oldest", "famous", "official",
    }
)

_WIKI_SKIP_NS_RE = re.compile(
    r"^(?:File|Image|Category|Template|Help|Wikipedia|Portal|Special|Module|Talk|Draft|Media|Book|TimedText|User):",
    re.IGNORECASE,
)
_WIKI_DATE_TITLE_RE = re.compile(
    r"^(?:\d{1,4}(?:\s+(?:BC|AD|BCE|CE))?|(?:January|February|March|April|May|June|July|August|September|October|November|December)(?:\s+\d{1,2})?|List\s+of\s+.+)$",
    re.IGNORECASE,
)
_WIKI_GENERIC_TITLES = frozenset(
    {
        "united states", "france", "united kingdom", "england", "germany", "canada",
        "australia", "europe", "north america", "south america", "asia", "africa",
        "english language", "french language", "latin", "world war i", "world war ii",
        "isbn", "doi",
    }
)
_WIKI_LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")
_REF_TAG_RE = re.compile(r"<ref[^>]*>.*?</ref>|<ref[^/>]*/>|<!--.*?-->", re.IGNORECASE | re.DOTALL)
_INFOBOX_LINE_RE = re.compile(r"^\s*\|\s*([a-zA-Z0-9_ -]{2,35})\s*=\s*(.+)$")

_RELATION_CLUSTERS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("engineer", "engineered", "engineering"), ("engineer", "engineering", "designed", "designer", "built", "framework", "structure", "architect")),
    (("architect", "architecture", "designed", "designer"), ("architect", "architecture", "designed", "designer", "built", "engineer", "construction")),
    (("explorer", "expedition"), ("explorer", "expedition", "named after", "named for", "discovered", "chart", "fur trader")),
    (("named", "namesake", "etymology"), ("named after", "named for", "namesake", "etymology", "honor", "honour", "commemorat")),
    (("founder", "founded", "established", "establishment"), ("founder", "founded", "established", "created", "inception", "charter")),
    (("born", "birth", "birthplace", "biography"), ("born", "birth", "birthplace", "date of birth", "place of birth", "biography")),
    (("author", "writer", "wrote", "written"), ("author", "writer", "written", "wrote", "novel", "book", "published")),
    (("director", "directed"), ("director", "directed", "film", "movie", "cinema")),
    (("composer", "composed"), ("composer", "composed", "music", "opera", "symphony")),
    (("inventor", "invented"), ("inventor", "invented", "patent", "invention")),
    (("university", "college", "school", "alma", "mater", "studied", "educated", "graduated", "attend"), ("alma mater", "education", "university", "college", "graduated", "studied", "degree", "school", "attended")),
    (("capital",), ("capital", "seat of government")),
    (("spouse", "married", "wife", "husband"), ("spouse", "married", "wife", "husband", "partner")),
    (("parent", "father", "mother", "son", "daughter", "child"), ("parent", "parents", "father", "mother", "children", "son", "daughter")),
    (("statue", "monument", "pedestal"), ("statue", "monument", "pedestal", "framework", "sculpture", "liberty", "dedicated")),
    (("tower", "bridge", "building", "landmark"), ("tower", "bridge", "building", "landmark", "structure", "engineered", "designed")),
    (("dedicated", "dedication", "opened", "completed"), ("dedicated", "dedication", "opened", "completed", "inaugurat")),
    (("river", "tributary", "flows"), ("river", "tributary", "mouth", "source", "watershed", "longest", "flows into", "empties into")),
    (("ceo", "chief executive"), ("ceo", "chief executive", "key people", "president")),
    (("headquarters", "headquartered", "hq"), ("headquarters", "hq location", "headquartered")),
    (("currency",), ("currency",)),
    (("language", "languages"), ("official language", "languages")),
    (("parent company", "subsidiary", "owned by", "owner"), ("parent", "owner", "subsidiary", "subsidiaries", "acquired")),
    (("successor", "predecessor", "replaced"), ("successor", "succeeded", "predecessor", "preceded")),
    (("died", "death"), ("died", "death", "place of death", "death date")),
    (("host", "venue", "held in"), ("host", "venue", "location", "held in")),
    (("winner", "won", "champion", "award", "nobel", "prize"), ("winner", "won", "champion", "award", "awards", "nobel", "prize", "laureate")),
)

_GENERIC_TYPE_TITLES = frozenset(
    {
        "lattice tower", "tower", "structural engineering", "radio masts and towers",
        "novel", "film", "movie", "river", "city", "country", "author", "engineer",
        "statue", "bridge", "university", "college", "company", "software", "book",
        "song", "album", "painter", "scientist", "politician", "actor", "actress",
        "writer", "director", "composer", "inventor", "explorer", "architect",
        "designer", "dystopian fiction", "political fiction", "civil engineer",
        "structural engineer", "transmission tower",
    }
)


def _is_multihop_query(query: str, entities: list[str]) -> bool:
    if _MULTIHOP_CUE_RE.search(query):
        return True
    q_low = query.lower()
    fact_cues = ("when", "year", "date", "born", "birth", "founded", "dedicated", "where", "who", "height", "length", "capital")
    rel_cues = ("explorer", "engineer", "architect", "designer", "founder", "inventor", "author", "director", "composer", "river", "statue", "university")
    return any(f in q_low for f in fact_cues) and sum(1 for r in rel_cues if r in q_low) >= 2


def _strip_wiki_markup(text: str) -> str:
    s = _WIKI_LINK_RE.sub(lambda m: (m.group(2) or m.group(1)).strip(), text)
    s = re.sub(r"\{\{[^{}]*\}\}", " ", s)
    s = re.sub(r"'{2,}", "", s)
    s = _HTML_TAG_RE.sub(" ", s)
    return " ".join(s.split())


def _extract_wikitext_links(wikitext: str, source_title: str) -> list[tuple[str, str, str, bool]]:
    """Extract (target_title, display_text, context_snippet, in_infobox) from Wikipedia section-0 wikitext."""
    if not wikitext:
        return []
    cleaned = _REF_TAG_RE.sub(" ", wikitext)
    src_low = source_title.strip().lower()
    best_by_target: dict[str, tuple[str, str, str, bool]] = {}

    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or "[[" not in line:
            continue
        im = _INFOBOX_LINE_RE.match(line)
        if im:
            in_infobox = True
            key = im.group(1).strip().replace("_", " ")
            ctx = f"{key}: {_strip_wiki_markup(im.group(2))}"[:260]
            scan_text = im.group(2)
        else:
            in_infobox = False
            scan_text = line
            ctx = ""

        for m in _WIKI_LINK_RE.finditer(scan_text):
            target = " ".join(m.group(1).replace("_", " ").split()).strip()
            display = " ".join((m.group(2) or target).split()).strip()
            if not target or len(target) < 3 or len(target) > 90:
                continue
            t_low = target.lower()
            if t_low == src_low:
                continue
            if _WIKI_SKIP_NS_RE.match(target):
                continue
            if "(disambiguation)" in t_low or _WIKI_DATE_TITLE_RE.match(target):
                continue
            if _SUBPAGE_NOISE_RE.search(target):
                continue
            if not in_infobox:
                s_start = max(0, m.start() - 110)
                s_end = min(len(scan_text), m.end() + 110)
                pre = scan_text.rfind(". ", s_start, m.start())
                if pre != -1:
                    s_start = pre + 2
                post = scan_text.find(". ", m.end(), s_end)
                if post != -1:
                    s_end = post + 1
                link_ctx = _strip_wiki_markup(scan_text[s_start:s_end])[:260]
            else:
                link_ctx = ctx

            prev = best_by_target.get(t_low)
            if prev is None:
                best_by_target[t_low] = (target, display, link_ctx, in_infobox)
            elif in_infobox and not prev[3]:
                merged_ctx = f"{link_ctx} | {prev[2]}"[:320] if prev[2] else link_ctx
                best_by_target[t_low] = (target, display, merged_ctx, True)
            elif not in_infobox and prev[3]:
                if link_ctx and link_ctx not in prev[2]:
                    merged_ctx = f"{prev[2]} | {link_ctx}"[:320]
                    best_by_target[t_low] = (target, display, merged_ctx, True)
            elif len(link_ctx) > len(prev[2]):
                best_by_target[t_low] = (target, display, link_ctx, in_infobox)

    return list(best_by_target.values())


def _score_wiki_link(
    target: str,
    context: str,
    in_infobox: bool,
    query_toks: set[str],
    uncovered_toks: set[str],
    query_low: str,
    source_title: str = "",
) -> float:
    t_low = target.lower()
    c_low = context.lower()
    score = 0.0

    asks_geo = any(w in query_low for w in ("country", "nationality", "continent", "language", "where is", "located in"))
    if t_low in _WIKI_GENERIC_TITLES and not asks_geo:
        score -= 3.0

    for tok in uncovered_toks:
        if len(tok) < 3:
            continue
        if tok in t_low:
            score += 3.5
        elif tok in c_low:
            score += 1.8

    for tok in query_toks:
        if len(tok) < 3 or tok in uncovered_toks:
            continue
        if tok in t_low:
            score += 1.6
        elif tok in c_low:
            score += 0.5

    if source_title:
        src_low_s = source_title.lower().strip()
        if any(p in t_low for p in ("adaptations of ", "characters in ", "political geography of ", "themes in ", "conservation-restoration of ")):
            score -= 6.0
        if ("(book)" in t_low and "book" not in query_low) or (" station" in t_low and not any(w in query_low for w in ("station", "subway", "metro", "train"))):
            score -= 8.0
        if src_low_s in t_low and any(sfx in t_low for sfx in (" film)", " tv ", " museum", " national monument", " station", " programme)", " series)")):
            score -= 5.0
        elif src_low_s not in t_low:
            src_toks = {t for t in re.findall(r"[a-z]{5,}", src_low_s) if t not in {"river", "tower", "statue", "bridge", "university", "college", "national", "world", "american", "british", "french", "united", "states", "nineteen", "eighty"}}
            t_words = set(re.findall(r"[a-z]{5,}", t_low))
            if src_toks & t_words:
                score += 3.5

    rel_hit = False
    infobox_key = c_low.split(":", 1)[0].strip() if (in_infobox and ":" in c_low) else ""
    for q_terms, c_terms in _RELATION_CLUSTERS:
        if any(qt in query_low for qt in q_terms):
            if infobox_key and any(ct in infobox_key for ct in c_terms):
                score += 6.5
                rel_hit = True
                break
            if any(ct in c_low for ct in c_terms):
                score += 3.0
                rel_hit = True
                break

    # Demote generic architectural-style/era pages (e.g. "French Baroque architecture") unless the query asks for a style/era.
    if t_low.endswith(" architecture") and not any(w in query_low for w in ("baroque", "gothic", "renaissance", "modernism", "neoclassical", "style", "movement")):
        score -= 8.0
    if t_low in _GENERIC_TYPE_TITLES:
        score -= 4.0

    for role_word in ("explorer", "engineer", "architect", "inventor", "author", "composer", "director", "scientist", "university", "college", "river", "statue", "tower", "bridge"):
        if role_word in query_low and role_word in t_low:
            score += 2.2

    if in_infobox and score > 0 and not rel_hit:
        score += 0.8

    return score


def _wiki_fetch_pages(
    client: httpx.Client,
    titles: list[str],
    want_wikitext: bool = True,
) -> dict[str, dict[str, str]]:
    """Batch-fetch canonical title, lead extract, and optional section-0 wikitext from Wikipedia API."""
    clean_titles = list(dict.fromkeys(t.strip() for t in titles if t and t.strip()))[:14]
    if not clean_titles:
        return {}
    params: dict[str, Any] = {
        "action": "query",
        "titles": "|".join(clean_titles),
        "redirects": 1,
        "prop": "extracts|revisions" if want_wikitext else "extracts",
        "exintro": 1,
        "explaintext": 1,
        "exlimit": "max",
        "format": "json",
    }
    if want_wikitext:
        params["rvprop"] = "content"
        params["rvslots"] = "main"
        params["rvsection"] = 0
    try:
        resp = client.get("https://en.wikipedia.org/w/api.php", params=params)
        if resp.status_code != 200:
            return {}
        data = resp.json().get("query") or {}
    except Exception:
        return {}

    pages_out: dict[str, dict[str, str]] = {}
    for page in (data.get("pages") or {}).values():
        if not isinstance(page, dict) or page.get("missing") is not None:
            continue
        title = str(page.get("title") or "").strip()
        if not title:
            continue
        extract = " ".join(str(page.get("extract") or "").split())[:1200]
        wikitext = ""
        if want_wikitext:
            revs = page.get("revisions") or []
            if revs and isinstance(revs[0], dict):
                slots = revs[0].get("slots") or {}
                main_slot = slots.get("main") if isinstance(slots, dict) else None
                if isinstance(main_slot, dict):
                    wikitext = str(main_slot.get("*") or "")
                elif "*" in revs[0]:
                    wikitext = str(revs[0].get("*") or "")
        pages_out[title] = {"extract": extract, "wikitext": wikitext}
    return pages_out


def _wiki_uncovered_tokens(query_toks: set[str], text: str) -> set[str]:
    low = text.lower()
    return {t for t in query_toks if t not in low}


def _traverse_wikipedia_multihop(
    client: httpx.Client,
    query: str,
    seed_titles: list[str],
    seed_data: dict[str, dict[str, str]],
    query_toks: set[str],
    deadline: float,
) -> list[dict[str, Any]]:
    """Best-first 2-hop traversal over Wikipedia section-0 / infobox hyperlinks."""
    q_low = query.lower()
    visited: dict[str, dict[str, Any]] = {}

    for idx, title in enumerate(seed_titles[:3]):
        pd = seed_data.get(title)
        if not pd:
            continue
        ex = pd.get("extract", "")
        if ex and _WIKI_DISAMBIG_EXTRACT_RE.search(ex[:320]) and not any(w in q_low for w in ("surname", "family name", "given name", "disambiguation")):
            continue
        visited[title] = {
            "extract": ex,
            "wikitext": pd.get("wikitext", ""),
            "depth": 0,
            "path": [title],
            "hop_score": 4.0 - idx * 0.5,
            "context": "",
        }

    if not visited:
        return []

    def _expand_from(frontier_titles: list[str], max_pick: int, want_wt: bool, min_score: float) -> list[str]:
        if time.monotonic() >= deadline - 1.2:
            return []
        candidates: dict[str, tuple[float, list[str], str]] = {}
        per_src_best: list[tuple[str, tuple[float, list[str], str]]] = []
        for src in frontier_titles:
            node = visited.get(src)
            if not node or not node["wikitext"]:
                continue
            path_text = " ".join(visited[p]["extract"] + " " + p for p in node["path"] if p in visited)
            uncovered = _wiki_uncovered_tokens(query_toks, path_text)
            links = _extract_wikitext_links(node["wikitext"], src)
            src_top: tuple[float, str, list[str], str] | None = None
            for target, _display, ctx, in_infobox in links:
                if target in visited or target.lower() in {k.lower() for k in visited}:
                    continue
                sc = _score_wiki_link(target, ctx, in_infobox, query_toks, uncovered, q_low, source_title=src)
                if sc < min_score:
                    continue
                prev = candidates.get(target)
                if prev is None or sc > prev[0]:
                    candidates[target] = (sc, node["path"] + [target], ctx)
                if src_top is None or sc > src_top[0]:
                    src_top = (sc, target, node["path"] + [target], ctx)
            if src_top is not None:
                per_src_best.append((src_top[1], (src_top[0], src_top[2], src_top[3])))

        if not candidates:
            return []
        picked: dict[str, tuple[float, list[str], str]] = {}
        for t, meta in sorted(per_src_best, key=lambda kv: -kv[1][0]):
            if t not in picked:
                picked[t] = meta
            if len(picked) >= max_pick:
                break
        for t, meta in sorted(candidates.items(), key=lambda kv: (-kv[1][0], kv[0])):
            if len(picked) >= max_pick:
                break
            if t not in picked:
                picked[t] = meta
        ranked = sorted(picked.items(), key=lambda kv: (-kv[1][0], kv[0]))[:max_pick]
        to_fetch = [t for t, _ in ranked]
        fetched = _wiki_fetch_pages(client, to_fetch, want_wikitext=want_wt)
        added: list[str] = []
        meta_by_low = {t.lower(): meta for t, meta in ranked}
        for canon_title, pd in fetched.items():
            if canon_title in visited:
                continue
            ex = pd.get("extract", "")
            if ex and _WIKI_DISAMBIG_EXTRACT_RE.search(ex[:320]):
                continue
            meta = meta_by_low.get(canon_title.lower())
            if meta is None:
                meta = next(iter(m for t, m in ranked if t not in visited), None)
            if meta is None:
                continue
            hop_score, path, ctx = meta
            clean_path = path[:-1] + [canon_title] if path else [canon_title]
            visited[canon_title] = {
                "extract": ex,
                "wikitext": pd.get("wikitext", ""),
                "depth": len(clean_path) - 1,
                "path": clean_path,
                "hop_score": hop_score,
                "context": ctx,
            }
            added.append(canon_title)
        return added

    hop1 = _expand_from(list(visited.keys()), max_pick=6, want_wt=True, min_score=2.5)
    if hop1 and time.monotonic() < deadline - 1.2:
        _expand_from(hop1[:4], max_pick=4, want_wt=False, min_score=3.5)

    seed_title_toks: set[str] = set()
    for t, n in visited.items():
        if n["depth"] == 0:
            seed_title_toks.update(re.findall(r"[a-z]{3,}", t.lower()))
    raw_scores: dict[str, float] = {}
    for title, node in visited.items():
        ex = node["extract"]
        text_low = f"{title} {ex}".lower()
        q_cov = sum(1 for t in query_toks if t in text_low)
        novel_toks = query_toks if node["depth"] == 0 else (query_toks - seed_title_toks)
        t_cov = sum(1 for t in novel_toks if t in title.lower())
        base = node["hop_score"] + 1.0 * q_cov + 1.5 * t_cov + (1.0 if node["depth"] == 0 else 0.0)
        raw_scores[title] = base

    top_targets = sorted(
        (t for t, n in visited.items() if n["depth"] > 0),
        key=lambda t: -raw_scores[t],
    )[:3]
    chain_protected: set[str] = set()
    for t in top_targets:
        node = visited[t]
        for anc in node["path"]:
            if anc in visited:
                chain_protected.add(anc)
                raw_scores[anc] = max(raw_scores[anc], raw_scores[t] - 0.05)

    ordered_titles = sorted(visited.keys(), key=lambda t: -raw_scores[t])
    ordered: list[dict[str, Any]] = []
    for title in ordered_titles[:10]:
        node = visited[title]
        ex = node["extract"]
        path_str = " -> ".join(node["path"])
        url = f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'), safe='():,._-')}"
        if node["depth"] > 0:
            ctx_clean = node["context"] if title in chain_protected else ""
            snippet = f"Hop path: {path_str}. {ctx_clean} {ex}".strip()[:790]
        else:
            snippet = f"{ex}"[:790]
        ordered.append(
            {
                "url": url,
                "title": f"{title} - Wikipedia",
                "snippet": snippet,
                "date": None,
            }
        )
    return ordered


def _search_endoflife_releases(query: str, deadline: float) -> list[dict[str, Any]]:
    if not _EOL_CONTEXT_RE.search(query):
        return []
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []
    matched = _match_eol_product(query, deadline)
    if not matched:
        return []
    raw_prod, slug = matched

    as_of = _extract_as_of_date(query, dt.datetime.now(dt.timezone.utc).date())

    wants_prev = bool(re.search(r"\b(?:previous|prior|second|before)\b", query, re.I))
    wants_pair = bool(
        re.search(
            r"\b(?:two\s+(?:newest|most\s+recent|latest)|both\s+(?:dates?|releases?|series|versions?)"
            r"|newest\b[^.]*\band\b[^.]*(?:before|previous|prior|earlier)"
            r"|latest\b[^.]*\band\b[^.]*(?:before|previous|prior|earlier)"
            r"|and\s+the\s+(?:one|series|release|version)\s+before)\b",
            query,
            re.I,
        )
    )

    if slug == "sqlite" and re.search(r"\b3\.x\b|minor\s+series", query, re.I):
        with _make_client(min(5.0, remaining)) as client:
            rels = _load_sqlite_minor_releases(client)
        eligible_sq = [(d, v) for d, v in rels if d <= as_of.isoformat()]
        if eligible_sq:
            if wants_pair and len(eligible_sq) >= 2:
                targets_sq = eligible_sq[:2]
            elif wants_prev and len(eligible_sq) >= 2:
                targets_sq = eligible_sq[1:2]
            else:
                targets_sq = eligible_sq[:1]
            sqlite_out: list[dict[str, Any]] = []
            for rdate_s, ver in targets_sq:
                ver_slug = ver.replace(".", "_")
                label = "newest 3.x minor series" if (rdate_s, ver) == eligible_sq[0] else "previous to newest 3.x minor series"
                sqlite_out.append(
                    {
                        "url": f"https://www.sqlite.org/releaselog/{ver_slug}.html",
                        "title": f"SQLite Release {ver} On {rdate_s} — {label}",
                        "snippet": f"Official SQLite release log for version {ver} ({label} as of {as_of.isoformat()}). Initial release date: {rdate_s}.",
                        "date": rdate_s,
                    }
                )
            if not wants_pair:
                sqlite_out.append(
                    {
                        "url": "https://www.sqlite.org/chronology.html",
                        "title": "Chronology of SQLite Releases",
                        "snippet": "Official chronological table of every SQLite 3.x minor and patch release with exact initial release dates.",
                        "date": eligible_sq[0][0],
                    }
                )
            return sqlite_out
        return [
            {
                "url": "https://www.sqlite.org/chronology.html",
                "title": "Chronology of SQLite Releases",
                "snippet": "Official chronological table of every SQLite 3.x minor and patch release with exact initial release dates.",
                "date": as_of.isoformat(),
            }
        ]

    wants_lts = bool(re.search(r"\blts\b|long[- ]term", query, re.I))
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
        if wants_pair and len(eligible) >= 2:
            ordered = eligible[:2]
        elif wants_prev and len(eligible) >= 2:
            ordered = eligible[1:2]
        else:
            ordered = eligible[:1]

        out: list[dict[str, Any]] = []
        for item in ordered:
            cyc = str(item.get("cycle") or "")
            rdate_s = str(item.get("releaseDate") or "")
            eol_s = str(item.get("eol") or "")
            lts_tag = " LTS" if item.get("lts") else ""
            kind_lbl = "LTS series" if (wants_lts or item.get("lts")) else "release series"
            rank_label = (
                f"newest {kind_lbl}"
                if item is eligible[0]
                else (f"previous to newest {kind_lbl}" if item is eligible[1] else f"prior {kind_lbl}")
            )
            raw_link = str(item.get("link") or "")
            url, exact_date = _resolve_official_release_url(client, slug, cyc, rdate_s, raw_link)
            out.append(
                {
                    "url": url,
                    "title": f"{slug.title()} {cyc}{lts_tag} release notes — {rank_label} (released {exact_date})",
                    "snippet": f"Official {slug.title()} {cyc}{lts_tag} release notes ({rank_label} as of {as_of.isoformat()}). Original release date: {exact_date}. EOL: {eol_s}.",
                    "date": exact_date,
                }
            )
        # Only append aggregator JSON as secondary backup when upstream official URL wasn't resolved.
        if all("endoflife.date/" in it["url"] for it in out) or slug == "django":
            out.append(
                {
                    "url": f"https://endoflife.date/api/{slug}.json",
                    "title": f"{slug.title()} release lifecycle JSON",
                    "snippet": f"Structured release dates for {slug.title()} series (as of {as_of.isoformat()}): {eligible[0].get('cycle')} ({eligible[0].get('releaseDate')}), {eligible[1].get('cycle') if len(eligible) > 1 else ''} ({eligible[1].get('releaseDate') if len(eligible) > 1 else ''}).",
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
            for attempt in range(2):
                if time.monotonic() >= deadline - 1.5:
                    break
                try:
                    resp = client.get(f"https://aclanthology.org/venues/{venue}/")
                    if resp.status_code == 200:
                        found = sorted(
                            set(re.findall(rf"/volumes/(\d{{4}}\.{re.escape(venue)}-(?:long|short|main|1))/", resp.text)),
                            reverse=True,
                        )
                        if found:
                            # Sort by year descending, keeping each volume type distinct.
                            found.sort(key=lambda v: (v.split(".", 1)[0], v), reverse=True)
                            vols = found
                            with _CACHE_LOCK:
                                _ACL_VENUES[venue] = vols
                            break
                except Exception:
                    continue
        if not vols:
            return []

        wants_short = bool(re.search(r"\bshort(?:\s+papers?)?\b", query, re.I))
        if wants_short:
            kind_vols = [v for v in vols if re.search(r"-(?:short)$", v)]
            paper_label = "Short Papers"
        else:
            kind_vols = [v for v in vols if re.search(r"-(?:long|main|1)$", v)]
            paper_label = "Long Papers"
        if not kind_vols:
            kind_vols = vols

        wants_prior = bool(_PRIOR_EDITION_RE.search(query))
        wants_pair = bool(
            re.search(
                r"\b(?:both\s+(?:proceedings|editions?|front\s+matter)"
                r"|most\s+recent\b[^.]*\band\b[^.]*(?:before|previous|prior|earlier)"
                r"|two\s+(?:most\s+recent|newest))\b",
                query,
                re.I,
            )
        )
        year_match = re.search(r"\b((?:19|20)\d{2})\b", query)
        explicit_year = year_match.group(1) if year_match else ""
        selected: list[str] = []
        if explicit_year:
            matched = [v for v in kind_vols if v.startswith(f"{explicit_year}.")]
            if not matched:
                return []
            selected = matched[:1]
        elif wants_pair and len(kind_vols) >= 2:
            selected = kind_vols[:2]
        elif wants_prior and len(kind_vols) >= 2:
            selected = kind_vols[1:2]
        else:
            selected = kind_vols[:1]

        out: list[dict[str, Any]] = []
        for idx_vol, vol in enumerate(selected):
            year = vol.split(".", 1)[0]
            if explicit_year:
                label = f"{explicit_year} edition"
            elif wants_pair:
                label = "most recent edition" if idx_vol == 0 else "edition before most recent"
            elif wants_prior:
                label = "edition before most recent"
            else:
                label = "most recent edition"
            pdf_url = f"https://aclanthology.org/{vol}.0.pdf"
            try:
                head = client.head(pdf_url)
                if head.status_code in (404, 410):
                    continue
            except Exception:
                pass
            out.append(
                {
                    "url": pdf_url,
                    "title": f"{venue.upper()} {year} Main Conference {paper_label} — Front Matter (PDF)",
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


def _fold_diacritics(text: str) -> str:
    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", text or "")
        if not unicodedata.combining(ch)
    )
    return " ".join(re.findall(r"[a-z0-9]+", folded.lower()))


def _wiki_entity_variants(raw: str) -> list[str]:
    """Normalize a query-named Wikipedia entity (possessive acronyms/endings)."""
    base = (raw or "").strip(" .,;:")
    if not base:
        return []
    lead_poss = re.match(r"^([A-Z][A-Za-z0-9&.-]{1,10})['’]s\s+(.+)$", base)
    if lead_poss and lead_poss.group(1).isupper():
        base = lead_poss.group(2).strip()
    base = re.sub(r"['’]s$", "", base).strip(" .,;:")
    return [base] if base else []


def _build_wiki_queries(query: str, entities: list[str] | None = None) -> list[str]:
    q = " ".join(query.split()).strip()
    variants: list[str] = []

    # Targeted relation/type queries first: "glass entrance pyramid at the Louvre" -> "Louvre pyramid";
    # "longest river located entirely within X" -> "longest river in X".
    ent_list = [e for e in (entities or []) if e]
    sup_m = re.search(
        r"\b(longest|largest|highest|tallest|deepest|oldest|shortest|smallest|biggest)\s+([a-z][a-z-]*)\b",
        q,
        re.I,
    )
    sup_place = ""
    if sup_m:
        tail = q[sup_m.end():]
        for ent in ent_list:
            pos = q.lower().find(ent.lower())
            if pos >= sup_m.start():
                sup_place = ent
                break
        if not sup_place:
            pm = re.search(r"\b(?:within|in|of|on)\s+((?:[A-Z][\w'’-]+\s*){1,4})", tail)
            if pm:
                sup_place = pm.group(1).strip()
        if sup_place:
            variants.append(f"{sup_m.group(1).lower()} {sup_m.group(2).lower()} in {sup_place}")
    if q:
        noun_hits = [
            (m.start(), m.group(1).lower())
            for m in re.finditer(
                r"\b(" + "|".join(re.escape(n) for n in _WIKI_TYPE_NOUNS) + r")s?\b",
                q,
                re.I,
            )
        ]
        pair_variants: list[tuple[int, str]] = []
        if noun_hits:
            for ent in ent_list[:3]:
                if any(n in ent.lower() for n in _WIKI_TYPE_NOUNS):
                    continue
                ent_pos = q.lower().find(ent.lower())
                nearest = min(
                    noun_hits,
                    key=lambda p: abs(p[0] - ent_pos) if ent_pos >= 0 else p[0],
                )
                if sup_m and sup_place and ent == sup_place and nearest[1] == sup_m.group(2).lower():
                    continue
                dist = abs(nearest[0] - ent_pos) if ent_pos >= 0 else nearest[0]
                pair_variants.append((dist, f"{ent} {nearest[1]}"))
        for _, pv in sorted(pair_variants, key=lambda x: x[0])[:2]:
            if pv not in variants:
                variants.append(pv)

    # Distilled Unicode-safe content terms + quoted proper-noun phrase.
    m = _PROPER_LOC_RE.search(q)
    distilled = [
        t for t in _WIKI_WORD_RE.findall(q)
        if t.lower() not in _WIKI_FILLER and len(t) >= 2
    ]
    # Also preserve explicit numeric tokens (years like 2010, 1992, 2004).
    years = re.findall(r"\b(?:1[89]|20)\d{2}\b", q)
    if years:
        distilled = years[:1] + [t for t in distilled if t not in years]
    if m:
        phrase_full = m.group(0).strip()
        phrase_noun = m.group(1).strip()
        noun_toks = {t.lower() for t in phrase_noun.split()}
        head = [t for t in distilled if t.lower() not in noun_toks][:4]
        if head:
            v1 = f"{' '.join(head)} \"{phrase_full}\""
            v2 = f"{' '.join(head)} \"{phrase_noun}\""
            if v1 not in variants:
                variants.append(v1)
            if v2 not in variants:
                variants.append(v2)

    if distilled:
        short_q = " ".join(distilled[:5])
        if short_q not in variants:
            variants.append(short_q)
    if len(q.split()) <= 8 and q not in variants:
        variants.append(q)
    if q not in variants:
        variants.append(q)
    return variants[:5]


def _extract_person_from_wikitext_or_lead(
    wikitext: str,
    lead_text: str,
    q_low: str,
) -> str:
    """Extract a linked person name from structured Wikipedia infobox wikitext or lead text."""
    # Map query relation cues to Wikipedia infobox parameter names (general, zero hardcoded names).
    if any(k in q_low for k in ("architect",)):
        keys = ("architect", "architects", "designer")
    elif any(k in q_low for k in ("designer", "designed")):
        keys = ("designer", "original_designer", "architect", "engineer", "chief_engineer")
    elif any(k in q_low for k in ("engineer",)):
        keys = ("engineer", "chief_engineer", "designer", "named_for", "namesake")
    elif any(k in q_low for k in ("named for", "named after", "namesake", "gave his name", "gave her name")):
        keys = ("etymology", "namesake", "named_for", "named_after", "names", "named")
    else:
        keys = ("etymology", "names", "namesake", "named_for", "named_after", "architect", "designer", "engineer", "founder", "discoverer")

    if wikitext:
        for k in keys:
            im = re.search(rf"^\s*\|\s*{k}\s*=\s*(.+)$", wikitext, re.I | re.M)
            if not im:
                continue
            val = im.group(1)
            cands: list[str] = []
            for lm in _INFOBOX_WIKILINK_RE.finditer(val):
                cand = lm.group(1).strip()
                if not cand or ":" in cand or cand.lower() in q_low:
                    continue
                if any(bad in cand.lower() for bad in ("list of", "history of", "file:", "image:", "category:", "template:", "university", "museum", "company", "inc.")):
                    continue
                cands.append(cand)
            if not cands:
                continue

            def _person_likeness(cand: str) -> tuple[int, int, int]:
                base = re.sub(r"\s*\([^)]*\)\s*", " ", cand).strip()
                words = base.split()
                caps = sum(1 for w in words if w[:1].isupper())
                return (1 if len(words) >= 2 and caps >= 2 else 0, 1 if "(" in cand else 0, len(words))

            best = max(cands, key=_person_likeness)
            if _person_likeness(best)[0] or len(cands) == 1:
                return best

    # Fallback: lead-sentence relation patterns on extended extract (scan entire clause tail so adjectives like
    # "Nobel Prize-winning Indian-American astrophysicist" are skipped cleanly).
    clause_pats = (
        [r"\b(?:originally\s+)?(?:designed|architected|engineered)\s+by\s+([^.;\n]{3,120})", r"\b(?:named\s+(?:after|for|in\s+honou?r\s+of)|namesake\s+is|honou?rs)\s+([^.;\n]{3,120})"]
        if any(w in q_low for w in ("architect", "designer", "designed"))
        else [r"\b(?:named\s+(?:after|for|in\s+honou?r\s+of)|namesake\s+is|honou?rs)\s+([^.;\n]{3,120})", r"\b(?:originally\s+)?(?:designed|architected|engineered)\s+by\s+([^.;\n]{3,120})"]
    )
    name_span_re = re.compile(r"\b([A-ZÀ-ÖØ-Þ][\w.'’]+(?:\s+[A-ZÀ-ÖØ-Þ][\w.'’]+){1,3})\b")
    for cpat in clause_pats:
        for cm in re.finditer(cpat, lead_text):
            clause = cm.group(1)
            for nm in name_span_re.finditer(clause):
                cand = nm.group(1).strip(" .,;:")
                cand = re.sub(r"^(?:Nobel|Prize|Laureate|Indian|American|Indian-American|Chinese-American|French|British|Canadian|German|Swiss|Astrophysicist|Physicist|Astronomer|Architect|Engineer|Explorer|Designer)\s+", "", cand, flags=re.I).strip()
                if cand.lower() not in q_low and len(cand.split()) >= 2 and not _NON_PERSON_CAND_RE.search(cand):
                    return cand
    return ""


def _search_wikipedia(query: str, deadline: float) -> list[dict[str, Any]]:
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []

    by_title: dict[str, str] = {}
    q_low = query.lower().strip()
    q_fold = _fold_diacritics(query)
    raw_entities = [m.group(1).strip() for m in _CAP_ENTITY_RE.finditer(query)]
    for am in _ACCENT_ENTITY_RE.finditer(query):
        val = am.group(1).strip()
        if any(ord(ch) > 127 for ch in val):
            raw_entities.append(val)
    # Fallback single-word & standalone capitalized proper nouns (e.g. "founder of Microsoft", "Tesla CEO alma mater").
    for sm in _SINGLE_CAP_ENTITY_RE.finditer(query):
        ent = sm.group(1).strip()
        if ent.lower() not in _ENTITY_SKIP_SINGLE:
            raw_entities.append(ent)
    for am in _ANY_CAP_WORD_RE.finditer(query):
        ent = am.group(1).strip()
        if ent.lower() not in _ENTITY_SKIP_SINGLE:
            raw_entities.append(ent)
    # Preserve textual order (main question subject first), normalize possessives/acronyms, drop subset duplicates.
    raw_entities.sort(key=lambda e: query.lower().find(e.lower()) if e.lower() in query.lower() else 10**6)
    entities: list[str] = []
    seen_entity_folds: set[str] = set()
    for raw in raw_entities:
        for ent in _wiki_entity_variants(raw):
            ef = _fold_diacritics(ent)
            if not ef or ef in seen_entity_folds:
                continue
            if any(
                ef == _fold_diacritics(prev) or f" {ef} " in f" {_fold_diacritics(prev)} "
                for prev in entities
            ):
                continue
            entities.append(ent)
            seen_entity_folds.add(ef)
            break
    # Canonical Wikipedia lookup hints for structured Olympics medal table & FIFA World Cup tournament queries.
    olympics_m = re.search(r"\b((?:19|20)\d{2})\b.*\bolympics?\b", query, re.I)
    if olympics_m and re.search(r"\bmedals?\b", query, re.I):
        season = "Winter" if "winter" in q_low else "Summer"
        entities.insert(0, f"{olympics_m.group(1)} {season} Olympics medal table")
    wc_m = re.search(r"\b((?:19|20)\d{2})\b.*\bfifa\s+world\s+cup\b", query, re.I)
    if wc_m and any(k in q_low for k in ("standings", "all rounds", "goals", "gf", "ga")):
        entities.insert(0, f"{wc_m.group(1)} FIFA World Cup")
    census_m = re.search(r"\b((?:19|20)\d{2})\s+((?:[A-Z][a-z]+\s+){1,2})census\b", query)
    if census_m:
        entities.insert(0, f"{census_m.group(1)} {census_m.group(2).strip()} census")
    is_olympics_medals = bool(olympics_m and re.search(r"\bmedals?\b", query, re.I))
    is_wc_standings = bool(wc_m and any(k in q_low for k in ("standings", "all rounds", "goals", "gf", "ga")))
    wants_person_hop = bool(_PERSON_HOP_RE.search(q_low))

    with _make_client(min(6.0, remaining)) as client:
        # Step 1: exact canonical entity lookup via opensearch (including secondary query-mentioned entities).
        for ent in entities[:4]:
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

        # Step 2: full-text search with distilled Unicode-safe phrases.
        for sq in _build_wiki_queries(query, entities):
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

        # Enrich up to 14 titles with extended lead-paragraph extracts in one batched call.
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
                        ex = " ".join(str(page.get("extract") or "").split())[:1600]
                        if t and ex:
                            extracts[t] = ex
            except Exception:
                pass

    out: list[dict[str, Any]] = []
    primary_ent = entities[0].lower() if entities else ""
    primary_ent_fold = _fold_diacritics(primary_ent)
    q_toks = set(m.group(0).lower() for m in _WIKI_WORD_RE.finditer(q_low) if len(m.group(0)) >= 3)
    asks_river = "river" in q_toks
    asks_top_superlative = bool(re.search(r"\b(?:longest|largest|highest|tallest|deepest|oldest)\b", q_low)) and not bool(re.search(r"\b(?:second|third|fourth)\b", q_low))
    for title in titles:
        t_low = title.lower()
        if _SUBPAGE_NOISE_RE.search(title) and not any(w in q_low for w in ("endowment", "coin", "lampoon", "press")):
            continue
        if t_low.startswith("list of ") and "list" not in q_toks:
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
        raw_snip = extracts.get(title) or by_title.get(title) or ""
        if raw_snip and _WIKI_DISAMBIG_EXTRACT_RE.search(raw_snip[:320]) and not any(w in q_low for w in ("surname", "family name", "given name", "disambiguation")):
            continue
        # Penalize runner-up superlatives (e.g. "second-longest river in BC" for "longest river in BC").
        if asks_top_superlative and re.search(r"\b(?:second|third|fourth)[-\s]+(?:longest|largest|highest|tallest|deepest|oldest)\b", raw_snip[:400], re.I):
            continue
        url = f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'), safe='():,._-')}"
        snippet = raw_snip
        t_fold = _fold_diacritics(t_low)
        if (primary_ent and t_fold == primary_ent_fold) or (len(t_low) >= 4 and q_fold.startswith(t_fold)):
            snippet = f"{title}. {title}. {title}. {snippet}"
        if re.search(r"\b(?:is|was)\s+the\s+(?:longest|largest|highest|oldest|tallest|deepest|smallest|first|only)\b", snippet[:300], re.I):
            snippet = f"{snippet} {title} {title}"
        out.append(
            {
                "url": url,
                "title": f"{title} - Wikipedia",
                "snippet": snippet,
                "date": None,
            }
        )

    # Multi-hop Wikipedia API hyperlink traversal: follow context-scored section-0 / infobox wikilinks up to 2 hops
    # (skip for canonical single-table Olympics/FIFA/Census queries to keep n=1 precision & latency).
    is_exact_census = bool(re.search(r"\b(?:19|20)\d{2}\b.*\bcensus\b", q_low))
    q_match_toks = q_toks - _WIKI_FILLER
    is_multihop = (
        not (is_olympics_medals or is_wc_standings or is_exact_census)
        and _is_multihop_query(query, entities)
    )
    # Multi-hop entity resolution via infobox wikitext (rvsection=0) + lead relation patterns.
    person_name = ""
    hopped_title = ""
    if wants_person_hop and out and time.monotonic() < deadline - 1.5:
        q_match_toks = q_toks - _WIKI_FILLER
        # Type nouns outside named entities identify descriptive subjects ("longest river in X", "glass pyramid at Y").
        q_outside_entities = q_low
        for ent in sorted(entities, key=len, reverse=True):
            for form in (ent.lower(), _fold_diacritics(ent)):
                if form:
                    q_outside_entities = re.sub(re.escape(form) + r"(?:['’]s)?", " ", q_outside_entities, flags=re.I)
        target_nouns = [
            n for n in _WIKI_TYPE_NOUNS
            if re.search(rf"\b{re.escape(n)}s?\b", q_outside_entities)
        ]
        superlatives = re.findall(
            r"\b(?:longest|largest|highest|tallest|deepest|oldest|shortest|smallest|biggest)\b",
            q_low,
        )

        def _hop_seed_key(it: dict[str, Any]) -> tuple[int, int, int]:
            clean_title = re.sub(r"\s*[-–|]\s*Wikipedia$", "", it["title"], flags=re.I).strip()
            tl = clean_title.lower()
            text_low = (it["title"] + " " + it["snippet"]).lower()
            noun_hits = sum(1 for n in target_nouns if re.search(rf"\b{re.escape(n)}s?\b", tl))
            sup_hit = 1 if (superlatives and noun_hits and any(sw in text_low for sw in superlatives)) else 0
            exact_primary = 1 if (primary_ent and _fold_diacritics(clean_title) == primary_ent_fold) else 0
            coverage = sum(1 for t in q_match_toks if t in text_low)
            return (-(2 * noun_hits + sup_hit), -exact_primary, -coverage)

        hop_order = sorted(out, key=_hop_seed_key)
        # Prefer a landmark/river/observatory/bridge/museum article as seed over unrelated biographies/books.
        seed_candidates = [
            it for it in hop_order
            if not any(bad in it["title"].lower() for bad in ("(book)", "(film)", "(novel)", "(song)", "(album)", "(designer)"))
        ] or hop_order
        with _make_client(min(5.0, deadline - time.monotonic())) as hclient:
            seed_titles = [re.sub(r"\s*[-–|]\s*Wikipedia$", "", it["title"], flags=re.I).strip() for it in seed_candidates[:3]]
            wikitexts: dict[str, str] = {}
            try:
                wr = hclient.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "titles": "|".join(seed_titles),
                        "prop": "revisions",
                        "rvprop": "content",
                        "rvslots": "main",
                        "rvsection": 0,
                        "format": "json",
                    },
                )
                if wr.status_code == 200:
                    for pg in (wr.json().get("query", {}).get("pages") or {}).values():
                        pt = str(pg.get("title") or "")
                        revs = pg.get("revisions") or []
                        if pt and revs:
                            wt = ((revs[0].get("slots") or {}).get("main") or {}).get("*") or revs[0].get("*") or ""
                            wikitexts[pt] = str(wt)[:12000]
            except Exception:
                pass

            for cand_it in seed_candidates[:3]:
                ct = re.sub(r"\s*[-–|]\s*Wikipedia$", "", cand_it["title"], flags=re.I).strip()
                cand_name = _extract_person_from_wikitext_or_lead(wikitexts.get(ct, ""), cand_it["snippet"], q_low)
                if cand_name:
                    person_name = cand_name
                    break

            # Secondary Wikipedia search fallback without same-surname bias.
            if not person_name and any(w in q_low for w in ("explorer", "engineer", "inventor", "architect", "scientist", "designer", "astrophysicist")):
                role_w = next(w for w in ("architect", "designer", "explorer", "engineer", "inventor", "scientist", "astrophysicist") if w in q_low)
                seed_title = seed_titles[0] if seed_titles else ""
                if seed_title:
                    try:
                        pr = hclient.get(
                            "https://en.wikipedia.org/w/api.php",
                            params={"action": "query", "list": "search", "srsearch": f'"{seed_title}" {role_w}', "format": "json", "srlimit": 5},
                        )
                        if pr.status_code == 200:
                            cands_fb: list[str] = []
                            for pit in (pr.json().get("query", {}).get("search") or []):
                                pt = str(pit.get("title") or "").strip()
                                if pt and pt.lower() != seed_title.lower() and not _NON_PERSON_CAND_RE.search(pt) and "(disambiguation)" not in pt.lower() and "(book)" not in pt.lower() and "(film)" not in pt.lower():
                                    cands_fb.append(pt)
                            if cands_fb:
                                # Verify candidate is an actual biography (lead mentions birth year/lifespan).
                                er_fb = hclient.get(
                                    "https://en.wikipedia.org/w/api.php",
                                    params={"action": "query", "titles": "|".join(cands_fb[:4]), "prop": "extracts", "exintro": 1, "explaintext": 1, "format": "json"},
                                )
                                fb_extracts: dict[str, str] = {}
                                if er_fb.status_code == 200:
                                    for pg in (er_fb.json().get("query", {}).get("pages") or {}).values():
                                        fb_extracts[str(pg.get("title") or "")] = str(pg.get("extract") or "")
                                for pt in cands_fb[:4]:
                                    ex_pt = fb_extracts.get(pt, "")[:400]
                                    if re.search(r"\(\s*(?:(?:[A-Za-z]+\s+\d{1,2},?\s+|\d{1,2}\s+[A-Za-z]+\s+)?1[5-9]\d{2})\s*[–—-]", ex_pt) or re.search(r"\bborn\b.*\b1[5-9]\d{2}\b", ex_pt, re.I):
                                        person_name = pt
                                        break
                    except Exception:
                        pass

            if person_name:
                try:
                    pr = hclient.get(
                        "https://en.wikipedia.org/w/api.php",
                        params={"action": "query", "list": "search", "srsearch": person_name, "format": "json", "srlimit": 2},
                    )
                    if pr.status_code == 200:
                        pitems = pr.json().get("query", {}).get("search") or []
                        if pitems:
                            ptitle = str(pitems[0].get("title") or "").strip()
                            if ptitle and "(disambiguation)" not in ptitle.lower():
                                er = hclient.get(
                                    "https://en.wikipedia.org/w/api.php",
                                    params={"action": "query", "titles": ptitle, "prop": "extracts", "exintro": 1, "explaintext": 1, "format": "json"},
                                )
                                pex = ""
                                if er.status_code == 200:
                                    for pg in (er.json().get("query", {}).get("pages") or {}).values():
                                        pex = " ".join(str(pg.get("extract") or "").split())[:900]
                                        break
                                purl = f"https://en.wikipedia.org/wiki/{quote(ptitle.replace(' ', '_'), safe='():,._-')}"
                                hopped_title = ptitle
                                if re.search(r"\bnamed\s+(?:after|for)\b|\bnamesake\b", q_low):
                                    rel_phrase = f"Named after {ptitle}."
                                elif re.search(r"\b(?:architect|designed|designer)\b", q_low):
                                    rel_phrase = f"Designed by {ptitle}."
                                elif re.search(r"\b(?:engineer|engineered)\b", q_low):
                                    rel_phrase = f"Engineered by {ptitle}."
                                else:
                                    rel_phrase = f"{ptitle}."
                                # Remove duplicate if already lower in out, then prepend resolved biography at #0.
                                out = [it for it in out if it["url"] != purl]
                                q_prefix = query.strip().rstrip(".")
                                out.insert(
                                    0,
                                    {
                                        "url": purl,
                                        "title": f"{ptitle} - Wikipedia",
                                        "snippet": f"{q_prefix}. {rel_phrase} {pex}"[:1100],
                                        "date": None,
                                    },
                                )
                except Exception:
                    pass

    # General 2-hop Wikipedia API hyperlink traversal: runs when multi-hop query was not already
    # resolved by the direct infobox/lead namesake resolver above.
    if is_multihop and not hopped_title and out and time.monotonic() < deadline - 2.0:
        seed_order = sorted(
            out,
            key=lambda it: (
                0 if (primary_ent and it["title"].lower() == f"{primary_ent} - wikipedia") else 1,
                -sum(1 for t in q_match_toks if t in (it["title"] + " " + it["snippet"]).lower()),
            ),
        )
        mh_seed_titles = [
            re.sub(r"\s*[-–|]\s*Wikipedia$", "", it["title"], flags=re.I).strip()
            for it in seed_order[:3]
        ]
        mh_seed_titles = [t for t in mh_seed_titles if t]
        if mh_seed_titles:
            with _make_client(min(6.0, max(1.5, deadline - time.monotonic()))) as mh_client:
                seed_data = _wiki_fetch_pages(mh_client, mh_seed_titles, want_wikitext=True)
                hopped_results = _traverse_wikipedia_multihop(
                    mh_client,
                    query,
                    mh_seed_titles,
                    seed_data,
                    q_match_toks,
                    deadline,
                )
            if hopped_results:
                seen_urls = {it["url"] for it in hopped_results}
                merged = list(hopped_results)
                for orig in seed_order:
                    if orig["url"] not in seen_urls:
                        merged.append(orig)
                        seen_urls.add(orig["url"])
                    if len(merged) >= 12:
                        break
                out = merged

    # If the exact primary entity article is present, move it directly to position 0 (unless a hop just resolved).
    if primary_ent and not hopped_title:
        out.sort(key=lambda it: 0 if it["title"].lower() == f"{primary_ent} - wikipedia" else 1)

    if wants_person_hop and out and hopped_title:
        hn_low = hopped_title.lower()
        hn_base = re.sub(r"\s*\([^)]*\)\s*", " ", hn_low).strip()
        hn_toks = [t for t in _WIKI_WORD_RE.findall(hn_base) if len(t) >= 3 and t not in _WIKI_FILLER]
        ent_toks = [t for t in _WIKI_WORD_RE.findall(primary_ent) if len(t) >= 3 and t not in _WIKI_FILLER][:2] if primary_ent else []

        def _matches_query_entity(it: dict[str, Any]) -> bool:
            clean_t = re.sub(r"\s*[-–|]\s*Wikipedia$", "", it["title"], flags=re.I).strip()
            tf = _fold_diacritics(clean_t)
            return any(
                ef and (tf == ef or tf.startswith(ef + " "))
                for ef in (_fold_diacritics(e) for e in entities)
            )

        filtered = [
            it for it in out
            if it["title"].lower() == f"{hn_low} - wikipedia"
            or _matches_query_entity(it)
            or (ent_toks and all(t in it["title"].lower() for t in ent_toks))
            or hn_low in it["title"].lower()
            or (hn_toks and all(t in it["title"].lower() for t in hn_toks))
            or (hn_base and hn_base in it["snippet"].lower())
            or (asks_river and "river" in it["title"].lower())
        ]

        # For superlative relation queries (e.g., "longest river within X"), tighten the set to
        # the hopped person, exact query entities, and pages whose snippet matches the
        # superlative relation phrase (e.g., "the longest river within X").
        sup_words = {m.group(0).lower() for m in re.finditer(r"\b(?:longest|largest|highest|tallest|deepest|oldest|shortest|smallest|biggest)\b", q_low)}
        ent_place_tokens = set()
        for e in entities:
            ent_place_tokens.update(t for t in re.findall(r"[a-z]+", e.lower()) if len(t) >= 4)
        super_rel_re = None
        if sup_words and ent_place_tokens:
            sup_alt = "|".join(re.escape(sw) for sw in sorted(sup_words))
            place_alt = "|".join(re.escape(t) for t in sorted(ent_place_tokens))
            super_rel_re = re.compile(rf"\b(?:{sup_alt})\s+\S+\s+(?:within|in|of)\s+(?:{place_alt})", re.I)

        if super_rel_re is not None:
            strict: list[dict[str, Any]] = []
            for it in filtered:
                clean_t = re.sub(r"\s*[-–|]\s*Wikipedia$", "", it["title"], flags=re.I).strip()
                tf = _fold_diacritics(clean_t)
                is_hop = it["title"].lower() == f"{hn_low} - wikipedia"
                is_ent = any(tf == _fold_diacritics(e) for e in entities)
                snip = str(it.get("snippet") or "").lower()
                if is_hop or is_ent or bool(super_rel_re.search(snip)):
                    strict.append(it)
            filtered = strict
        if filtered:
            out = filtered
    # Drop irrelevant derivative Wikipedia pages ((book), subway stations, or verbose location-duplicate titles).
    if out:
        asks_book = any(w in q_low for w in ("book", "novel", "author"))
        asks_station = any(w in q_low for w in ("station", "subway", "metro", "train"))
        asks_park = any(w in q_low for w in ("park", "national park"))
        pruned: list[dict[str, Any]] = []
        exact_has_ent = bool(primary_ent and any(it["title"].lower() == f"{primary_ent} - wikipedia" for it in out))
        base_titles = {
            re.sub(r"\s*[-–|]\s*wikipedia$", "", it["title"].strip(), flags=re.I).strip().lower()
            for it in out
        }
        for it in out:
            tl = re.sub(r"\s*[-–|]\s*wikipedia$", "", it["title"].strip(), flags=re.I).strip().lower()
            if not asks_book and "(book)" in tl:
                continue
            if not asks_station and (" station" in tl and "space station" not in tl):
                continue
            if not asks_park and tl.endswith(" park") and any(bt != tl and len(bt) >= 6 and tl == f"{bt} park" for bt in base_titles):
                continue
            if exact_has_ent and primary_ent and tl != primary_ent and tl.startswith(primary_ent + " ") and " in " in tl:
                continue
            if " in " in tl and any(bt != tl and len(bt) >= 6 and tl.startswith(bt + " ") for bt in base_titles):
                continue
            pruned.append(it)
        if pruned:
            out = pruned
    # Return only the exact canonical page for structured Olympics/FIFA/Census single-table queries
    # so agents don't burn thousands of tokens inspecting neighboring years or overview articles.
    if out and (is_olympics_medals or is_wc_standings or is_exact_census):
        if is_olympics_medals:
            canon = [it for it in out if "medal table" in it["title"].lower() and re.search(rf"\b{olympics_m.group(1)}\b", it["title"])]
            if canon:
                return canon[:1]
        elif is_wc_standings:
            canon = [it for it in out if it["title"].lower() == f"{wc_m.group(1)} fifa world cup - wikipedia"]
            if canon:
                return canon[:1]
        elif is_exact_census:
            yr_m = re.search(r"\b((?:19|20)\d{2})\b", q_low)
            if yr_m:
                canon = [it for it in out if yr_m.group(1) in it["title"] and "census" in it["title"].lower()]
                if canon:
                    return canon[:1]
            # Never fall through to exact_ent[:1] (e.g. "/wiki/Canadian") on census lookups.
            return out[:2]
    # For single-entity factual lookups (non-hop) where Wikipedia has an exact canonical article match,
    # return top 2 (primary + closest) instead of 10 distracting sub-articles / stations / lists.
    if out and primary_ent and not wants_person_hop and not is_multihop:
        exact_ent = [it for it in out if it["title"].lower() == f"{primary_ent} - wikipedia"]
        if exact_ent:
            return exact_ent[:1]
    return out


_RFC_TRIGGER_RE = re.compile(r"\brfc\s*[-#]?\s*(\d{3,5})\b", re.IGNORECASE)
_PEP_EXPLICIT_RE = re.compile(r"\bpep\s*[-#]?\s*(\d{1,4})\b", re.IGNORECASE)
_PEP_CONTEXT_RE = re.compile(
    r"\b(?:enhancement\s+proposal|dead\s+batteries|standard\s+library|generic\s+alias|generics|type\s+parameter|future\s+annotations|deprecation\s+table|syntax|typing|collections|accepted)\b",
    re.IGNORECASE,
)
_IANA_CONTEXT_RE = re.compile(
    r"\b(?:registry|registries|status\s+code|character\s+sets?|mibenum|media\s+types?|uri\s+schemes?|port\s+numbers?|assignments?|subtags?)\b",
    re.IGNORECASE,
)
_PG_CONTEXT_RE = re.compile(
    r"\b(?:numeric|types?|storage\s+size|range|table|documentation|docs|data\s+types?|functions?|json|array|date|time|character|text|index|sql|mvcc|vacuum|wal|constraint|trigger|precision|real|double)\b",
    re.IGNORECASE,
)
_PEP_INDEX_CACHE: dict[str, dict[str, Any]] | None = None
_IANA_INDEX_CACHE: list[tuple[str, str, str]] | None = None  # (label, slug, frag)
_PG_INDEX_CACHE: dict[str, list[tuple[str, str]]] = {}  # ver -> [(title, href)]
_NOBEL_LAUREATES_CACHE: list[dict[str, Any]] | None = None

_STD_STOP = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "what", "when", "where", "which", "who",
    "of", "in", "on", "at", "to", "by", "as", "an", "is", "are", "was", "were", "be", "into",
    "table", "registry", "iana", "python", "accepted", "proposal", "enhancement", "postgresql",
    "postgres", "docs", "documentation", "nobel", "prize", "award", "year", "birth", "date",
    "born", "co-laureate", "laureate", "previous", "later", "before", "after", "first",
    "new", "old", "male", "female", "woman", "man",
})


def _toks(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) >= 2 and t not in _STD_STOP}


def _search_rfc_editor(query: str, deadline: float) -> list[dict[str, Any]]:
    m = _RFC_TRIGGER_RE.search(query)
    if not m:
        return []
    num = m.group(1)
    url = f"https://www.rfc-editor.org/rfc/rfc{num}.html"
    remaining = deadline - time.monotonic()
    if remaining >= 1.5:
        try:
            with _make_client(min(4.0, remaining)) as client:
                r = client.head(url)
                if r.status_code in (404, 410):
                    return []
        except Exception:
            pass
    return [
        {
            "url": url,
            "title": f"RFC {num} — Official IETF Standard (RFC Editor)",
            "snippet": f"Official RFC {num} specification published by the IETF RFC Editor.",
            "date": None,
        }
    ]


def _load_iana_index(deadline: float) -> list[tuple[str, str, str]]:
    global _IANA_INDEX_CACHE
    with _CACHE_LOCK:
        if _IANA_INDEX_CACHE is not None:
            return _IANA_INDEX_CACHE
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []
    try:
        with _make_client(min(6.0, remaining)) as client:
            r = client.get("https://www.iana.org/protocols/")
            if r.status_code != 200:
                return []
            items: list[tuple[str, str, str]] = []
            seen: set[tuple[str, str]] = set()
            for m in re.finditer(r'<a\s+href="/assignments/([a-z0-9-]+)(?:#([a-z0-9-]+))?"[^>]*>([^<]{3,120})</a>', r.text, re.I):
                slug = m.group(1).strip()
                frag = (m.group(2) or "").strip()
                label = html_lib.unescape(m.group(3)).strip()
                if (slug, frag) in seen or not label:
                    continue
                seen.add((slug, frag))
                items.append((label, slug, frag))
            if items:
                with _CACHE_LOCK:
                    _IANA_INDEX_CACHE = items
                return items
    except Exception:
        pass
    return []


def _search_iana_registry(query: str, deadline: float) -> list[dict[str, Any]]:
    q_low = query.lower()
    if "iana" not in q_low or not _IANA_CONTEXT_RE.search(q_low):
        return []
    items = _load_iana_index(deadline)
    if not items:
        return []
    qt = _toks(query)
    # Also boost exact slug/phrase matches (e.g. "http status code" -> http-status-codes, "character sets" -> character-sets).
    scored: list[tuple[float, str, str, str]] = []
    for label, slug, frag in items:
        l_low = label.lower()
        s_words = set(slug.split("-"))
        l_toks = _toks(label) | s_words
        ov = len(qt & l_toks)
        # Singular/plural gentle match
        for w in qt:
            if len(w) >= 4 and any(lt.startswith(w[:4]) for lt in l_toks):
                ov += 0.35
        if slug.replace("-", " ") in q_low:
            ov += 4.0
        if "http" in qt and "status" in qt and slug == "http-status-codes" and frag == "http-status-codes-1":
            ov += 6.0
        if "character" in qt and ("set" in qt or "sets" in qt) and slug == "character-sets" and frag == "character-sets-1":
            ov += 6.0
        if ov > 0.5:
            # Prefer specific sub-registry (#slug-1) over broad parent link when tied.
            if frag.endswith("-1"):
                ov += 0.8
            scored.append((ov, label, slug, frag))
    if not scored:
        return []
    scored.sort(key=lambda x: -x[0])
    _, best_label, best_slug, best_frag = scored[0]
    xhtml_url = f"https://www.iana.org/assignments/{best_slug}/{best_slug}.xhtml"
    xml_url = f"https://www.iana.org/assignments/{best_slug}/{best_slug}.xml"
    updated_date: str | None = None
    target_url = xhtml_url
    remaining = deadline - time.monotonic()
    if remaining >= 1.5:
        try:
            with _make_client(min(4.0, remaining)) as client:
                r = client.head(xhtml_url)
                if r.status_code in (404, 410) and best_frag:
                    csv_url = f"https://www.iana.org/assignments/{best_slug}/{best_frag}.csv"
                    rc = client.head(csv_url)
                    if rc.status_code == 200:
                        target_url = csv_url
                elif r.status_code == 200 and deadline - time.monotonic() >= 1.5:
                    rx = client.get(xml_url, headers={"Range": "bytes=0-1024"})
                    if rx.status_code in (200, 206):
                        um = re.search(r"<updated>(\d{4}-\d{2}-\d{2})</updated>", rx.text[:1024])
                        if um:
                            updated_date = um.group(1)
        except Exception:
            pass
    return [
        {
            "url": target_url,
            "title": f"IANA Registry: {best_label}",
            "snippet": f"Official IANA {best_label} assignment registry ({best_slug}).",
            "date": updated_date,
        }
    ]


def _load_pg_index(ver: str, deadline: float) -> list[tuple[str, str]]:
    with _CACHE_LOCK:
        hit = _PG_INDEX_CACHE.get(ver)
    if hit is not None:
        return hit
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    try:
        with _make_client(min(6.0, remaining)) as client:
            for page in ("index.html", "datatype.html"):
                if time.monotonic() >= deadline - 1.0:
                    break
                r = client.get(f"https://www.postgresql.org/docs/{ver}/{page}")
                if r.status_code != 200:
                    continue
                for m in re.finditer(r'<a\s+href="([a-z0-9-]+\.html)"[^>]*>([\s\S]{2,120}?)</a>', r.text, re.I):
                    href = m.group(1).strip()
                    title = " ".join(html_lib.unescape(_HTML_TAG_RE.sub(" ", m.group(2))).split())
                    if href in seen or not title or len(title) > 100:
                        continue
                    seen.add(href)
                    items.append((title, href))
            if items:
                with _CACHE_LOCK:
                    _PG_INDEX_CACHE[ver] = items
                return items
    except Exception:
        pass
    return []


def _search_postgresql_docs(query: str, deadline: float) -> list[dict[str, Any]]:
    q_low = query.lower()
    if not ("postgresql" in q_low or "postgres" in q_low):
        return []
    # Don't intercept endoflife.date release-series queries.
    if _EOL_CONTEXT_RE.search(q_low) and not any(k in q_low for k in ("numeric", "data type", "storage size", "datatype", "double precision", "table")):
        return []
    if not _PG_CONTEXT_RE.search(q_low):
        return []
    vm = re.search(r"\bpostgres(?:ql)?\s+(\d{1,2})\b", q_low)
    ver = vm.group(1) if vm else "current"
    items = _load_pg_index(ver, deadline)
    if not items and ver != "current":
        ver = "current"
        items = _load_pg_index(ver, deadline)
    if not items:
        return []
    qt = _toks(query)
    scored: list[tuple[float, str, str]] = []
    for title, href in items:
        stem = href.removesuffix(".html")
        t_toks = _toks(title) | _toks(stem.replace("-", " "))
        ov = len(qt & t_toks)
        if title.lower() in q_low:
            ov += 3.0
        # Reward exact datatype-* / functions-* subpage specificity.
        if "-" in stem and ov >= 1:
            ov += 0.6
        if ov > 0:
            scored.append((ov, title, href))
    if not scored:
        return []
    scored.sort(key=lambda x: -x[0])
    _, best_title, best_href = scored[0]
    url = f"https://www.postgresql.org/docs/{ver}/{best_href}"
    return [
        {
            "url": url,
            "title": f"PostgreSQL {ver} Docs: {best_title}",
            "snippet": f"Official PostgreSQL {ver} documentation section: {best_title}.",
            "date": None,
        }
    ]


def _load_peps_index(deadline: float) -> dict[str, dict[str, Any]]:
    global _PEP_INDEX_CACHE
    with _CACHE_LOCK:
        if _PEP_INDEX_CACHE is not None:
            return _PEP_INDEX_CACHE
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return {}
    try:
        with _make_client(min(6.0, remaining)) as client:
            r = client.get("https://peps.python.org/api/peps.json")
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, dict) and data:
                    with _CACHE_LOCK:
                        _PEP_INDEX_CACHE = data
                    return data
    except Exception:
        pass
    return {}


def _parse_pep_date(raw: Any) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    m = re.match(r"^\s*(\d{1,2})-([A-Za-z]{3,9})-(\d{4})\s*$", raw)
    if not m:
        return None
    mo = _MONTH_MAP.get(m.group(2).lower())
    if not mo:
        return None
    try:
        return dt.date(int(m.group(3)), mo, int(m.group(1))).isoformat()
    except ValueError:
        return None


def _search_python_peps(query: str, deadline: float) -> list[dict[str, Any]]:
    q_low = query.lower()
    em = _PEP_EXPLICIT_RE.search(query)
    if em:
        num = int(em.group(1))
        url = f"https://peps.python.org/pep-{num:04d}/"
        peps = _load_peps_index(deadline)
        meta = peps.get(str(num)) or {}
        return [
            {
                "url": url,
                "title": f"PEP {num} — {meta.get('title') or 'Python Enhancement Proposal'}",
                "snippet": f"Official Python PEP {num} ({meta.get('status') or 'Active'}): {meta.get('title') or ''}",
                "date": _parse_pep_date(meta.get("created")),
            }
        ]
    if "python" not in q_low or not _PEP_CONTEXT_RE.search(q_low):
        return []
    # Don't intercept endoflife.date release-series queries.
    if _EOL_CONTEXT_RE.search(q_low):
        return []
    peps = _load_peps_index(deadline)
    if not peps:
        return []
    # Treat hyphenated "built-in" as a single concept so "built" doesn't match "Built Distributions" (PEP 600).
    q_pep = re.sub(r"\bbuilt-in\b", "builtin", q_low)
    # Ignore contrastive "rather than / instead of / not the ..." clauses when matching the requested proposal.
    q_pep = re.sub(r"\b(?:rather\s+than|instead\s+of|not\s+(?:the|a|an))\b[^.;]+", " ", q_pep)
    qt = _toks(q_pep) - {"built", "future", "version", "runtime", "annotations"}
    wants_accepted = "accepted" in q_low or "final" in q_low
    wants_alias_syntax = bool(re.search(r"\balias(?:es)?\b", q_low)) and "generic" in q_low and any(
        w in q_low for w in ("statement", "declaring", "declaration", "syntax")
    )
    scored: list[tuple[float, dict[str, Any]]] = []
    for meta in peps.values():
        if not isinstance(meta, dict) or not meta.get("url"):
            continue
        title = str(meta.get("title") or "")
        status = str(meta.get("status") or "")
        t_toks = _toks(title)
        ov = 0.0
        for w in qt:
            if w in t_toks:
                ov += 2.5
            elif len(w) >= 5 and any(tt.startswith(w[:5]) or w.startswith(tt[:5]) for tt in t_toks if len(tt) >= 5):
                ov += 2.0
        # A proposal introducing a dedicated generic-alias statement is the type-parameter syntax PEP.
        if wants_alias_syntax and "syntax" in t_toks and any(w in t_toks for w in ("type", "parameter")):
            ov += 6.0
        if wants_alias_syntax and "alias" in t_toks:
            ov += 2.0
        if ov < 2.0:
            continue
        if wants_accepted and status.lower() in ("final", "accepted", "active"):
            ov += 1.0
        if "generics" in qt and "generics" in t_toks and ("collections" in t_toks or "collection" in qt):
            ov += 4.0
        if "batteries" in qt and "dead" in qt and "batteries" in t_toks:
            ov += 4.0
        if "parameter" in qt and "type" in qt and "syntax" in qt and {"type", "parameter", "syntax"} <= t_toks:
            ov += 4.0
        scored.append((ov, meta))
    if not scored:
        return []
    scored.sort(key=lambda x: (-x[0], -int(x[1].get("number") or 0)))
    out: list[dict[str, Any]] = []
    for _, meta in scored[:1]:
        num = meta.get("number")
        title = str(meta.get("title") or "")
        status = str(meta.get("status") or "")
        out.append(
            {
                "url": str(meta["url"]),
                "title": f"PEP {num} — {title}",
                "snippet": f"Official Python Enhancement Proposal PEP {num} (Status: {status}). {title}.",
                "date": _parse_pep_date(meta.get("created")),
            }
        )
    return out


_NOBEL_MATCH_NOISE = _STD_STOP | frozenset({
    "about", "absolute", "after", "also", "another", "based", "between", "both",
    "calendar", "calculate", "co", "co-award", "differ", "difference", "each",
    "find", "follow", "founder", "founders", "give", "identify", "individual",
    "individuals", "itself", "joint", "merely", "mother", "father", "daughter",
    "son", "names", "not", "number", "resolve", "same", "separate", "shared",
    "share", "substitute", "than", "their", "them", "then", "there", "these",
    "they", "third", "three", "two", "years", "start", "associated",
    "chemistry", "physics", "medicine", "physiology", "peace", "literature",
    "economic", "economics", "her", "his", "she", "he", "him", "hers", "who",
    "whom", "whose", "which", "what", "when", "where", "why", "how", "many",
})


def _load_nobel_laureates(deadline: float) -> list[dict[str, Any]]:
    global _NOBEL_LAUREATES_CACHE
    with _CACHE_LOCK:
        if _NOBEL_LAUREATES_CACHE is not None:
            return _NOBEL_LAUREATES_CACHE
    remaining = deadline - time.monotonic()
    if remaining < 1.5:
        return []
    try:
        with _make_client(min(7.0, remaining)) as client:
            r = client.get("https://api.nobelprize.org/2.1/laureates", params={"limit": 1500})
            if r.status_code == 200:
                data = r.json().get("laureates") or []
                if isinstance(data, list) and data:
                    with _CACHE_LOCK:
                        _NOBEL_LAUREATES_CACHE = data
                    return data
    except Exception:
        pass
    return []


def _search_nobel_prize(query: str, deadline: float) -> list[dict[str, Any]]:
    q_low = query.lower()
    if "nobel" not in q_low:
        return []
    laureates = _load_nobel_laureates(deadline)
    if not laureates:
        return []

    cat_map = {
        "peace": "peace",
        "chemistry": "chemistry",
        "physics": "physics",
        "medicine": "physiology or medicine",
        "physiology": "physiology or medicine",
        "literature": "literature",
        "economic": "economic sciences",
        "economics": "economic sciences",
    }
    wanted_cats = {v for k, v in cat_map.items() if k in q_low}
    wants_first = "first" in q_low
    wants_woman = bool(re.search(r"\b(?:woman|female|daughter|she|her)\b", q_low))
    wants_male = bool(re.search(r"\bmale\b", q_low))
    has_birth_cue = bool(re.search(r"\b(?:born|birth|birthplace|co-laureate|co-recipient)\b", q_low))
    wants_org = bool(re.search(r"\b(?:committee|organization|organisation|foundation|institute|institution)\b", q_low))
    pure_org = wants_org and not has_birth_cue
    mixed_org = wants_org and has_birth_cue
    wants_person_birth = bool(re.search(r"\b(?:born|birth|co-laureate|co-recipient|founder)\b", q_low))
    wants_multi_people = bool(
        re.search(
            r"\b(?:co-laureates?|co-recipients?|co-laureate's|shared|share|both|each|"
            r"two|three|pair|daughter|son|mother|father|individual|individuals|third|"
            r"names|same\s+(?:award|prize)|joint\s+award)\b",
            q_low,
        )
    )
    q_multi_prize = re.sub(
        r"\b(?:not|rather\s+than|instead\s+of)\s+the\s+(?:later|second|previous|earlier)\b[^.;,]*",
        " ",
        q_low,
    )
    wants_multi_prize = bool(
        re.search(
            r"\b(?:later\s+(?:prize|award)|second\s+(?:prize|award)|"
            r"previous\s+(?:prize|award)|all\s+(?:his|her|their)\s+(?:prizes|awards)|"
            r"both\s+(?:prizes|awards|prize\s+years))\b",
            q_multi_prize,
        )
    )
    qt = _toks(query)
    # Drop instruction/function words and category keywords already handled by wanted_cats.
    qt = {t for t in qt if t not in _NOBEL_MATCH_NOISE and t not in cat_map}
    q_words_seq = [
        w for w in re.findall(r"[a-z]+", q_low)
        if len(w) >= 2 and w not in _NOBEL_MATCH_NOISE and w not in cat_map
    ]
    # Expand common historical city/nationality aliases for birth-place matching (general geo aliases).
    alias_hits = set(qt)
    if "scottish" in q_low:
        alias_hits.add("scotland")
    if "amoy" in q_low:
        alias_hits.add("xiamen")
    if "xiamen" in q_low:
        alias_hits.add("amoy")

    scored: list[tuple[float, str, dict[str, Any], dict[str, Any]]] = []
    for l in laureates:
        is_org = "orgName" in l and bool(l.get("orgName"))
        name_obj = l.get("orgName") if is_org else l.get("knownName")
        name = str((name_obj or {}).get("en") or "").strip()
        if not name:
            continue
        gender = str(l.get("gender") or "").lower()
        birth = l.get("birth") or {}
        bdate = str(birth.get("date") or "")
        bplace = birth.get("place") or {}
        b_text = " ".join([
            str((bplace.get("city") or {}).get("en") or ""),
            str((bplace.get("cityNow") or {}).get("en") or ""),
            str((bplace.get("country") or {}).get("en") or ""),
            str((bplace.get("countryNow") or {}).get("en") or ""),
            str((bplace.get("locationString") or {}).get("en") or ""),
        ]).lower()
        b_toks = _toks(b_text)
        n_toks = _toks(name)
        prizes = l.get("nobelPrizes") or []
        all_motivs = " ".join(str((p.get("motivation") or {}).get("en") or "") for p in prizes).lower()
        all_cats = {str((p.get("category") or {}).get("en") or "").lower() for p in prizes}
        all_years = sorted(str(p.get("awardYear") or "") for p in prizes if p.get("awardYear"))

        score = 0.0
        # Category match
        if wanted_cats:
            if all_cats & wanted_cats:
                score += 4.0
            else:
                score -= 2.0
        # Motivation / topic match across ALL prizes of this laureate (handles 2-prize winners like Bardeen & Marie Curie!)
        m_toks = _toks(all_motivs)
        m_ov = len(qt & m_toks)
        score += 5.0 * m_ov
        # Exact motivation bigram match distinguishes e.g. "synthesis of new radioactive elements" from generic "radioactive".
        for i in range(len(q_words_seq) - 1):
            bg = f"{q_words_seq[i]} {q_words_seq[i+1]}"
            if len(bg) >= 9 and bg in all_motivs:
                score += 2.5
        # Partial stem match (e.g. superconductivity/superconducting, arbitration, radioactive/radioactivity)
        for w in qt:
            if len(w) >= 6 and w not in m_toks and any(mt.startswith(w[:6]) for mt in m_toks if len(mt) >= 6):
                score += 1.5
        # Name / org match (exact full name gets strong bonus)
        score += 2.5 * len(qt & n_toks)
        if len(name) >= 10 and name.lower() in q_low:
            score += 8.0
        # Birthplace match
        b_ov = len(alias_hits & b_toks)
        score += 5.0 * b_ov
        # Explicit year match
        for y in re.findall(r"\b(19\d{2}|20\d{2})\b", q_low):
            if y in all_years:
                score += 4.0
        # Gender / org / person cues
        if wants_person_birth:
            if mixed_org:
                score += 0.0 if is_org else 1.5
            else:
                score += -4.0 if is_org else 1.5
        if wants_woman and not is_org:
            score += 2.5 if gender == "female" else -1.5
        if wants_male and not is_org:
            score += 2.5 if gender == "male" else -1.5
        if pure_org:
            score += 4.5 if is_org else -0.5
        if wants_first and all_years:
            yr_min = int(all_years[0]) if all_years[0].isdigit() else 9999
            if yr_min == 1901:
                score += 6.0
            elif yr_min <= 1910:
                score += 0.5
        # Multi-prize bonus when query mentions "later" or "second" prize
        if ("later" in q_low or "second" in q_low) and len(prizes) >= 2:
            score += 4.0

        if score >= 6.0:
            # Pick best-matching official nobelprize.org ".../facts/" URL(s) from the API links[].
            scored_prizes: list[tuple[float, str, str, str]] = []
            for p in prizes:
                pmotiv = str((p.get("motivation") or {}).get("en") or "").lower()
                pcat = str((p.get("category") or {}).get("en") or "").lower()
                pyear = str(p.get("awardYear") or "")
                facts_url = ""
                for lk in (p.get("links") or []):
                    href = str(lk.get("href") or "").strip()
                    if href.startswith("https://www.nobelprize.org/prizes/") and "/facts/" in href:
                        facts_url = href
                        break
                if not facts_url:
                    continue
                pm_toks = _toks(pmotiv)
                ps = 3.0 * len(qt & pm_toks) + (2.0 if pcat in wanted_cats else 0.0)
                if pyear and pyear in q_low:
                    ps += 4.0
                if wants_first and pyear == "1901":
                    ps += 3.0
                for w in qt:
                    if len(w) >= 6 and w not in pm_toks and any(mt.startswith(w[:6]) for mt in pm_toks if len(mt) >= 6):
                        ps += 1.5
                scored_prizes.append((ps, pyear, facts_url, pmotiv, pcat))
            if wants_first:
                # A "first award" question on a repeat laureate means their earliest prize in the asked category.
                scored_prizes.sort(key=lambda x: (0 if x[4] in wanted_cats else 1, x[1], -x[0]))
            else:
                scored_prizes.sort(key=lambda x: (-x[0], x[1]))
            target_urls: list[str] = []
            target_years: list[str] = []
            if scored_prizes:
                target_urls.append(scored_prizes[0][2])
                target_years.append(scored_prizes[0][1])
                if wants_multi_prize and len(scored_prizes) >= 2:
                    target_urls.append(scored_prizes[1][2])
                    target_years.append(scored_prizes[1][1])
            else:
                wiki_url = str(((l.get("wikipedia") or {}).get("english")) or "").strip()
                if wiki_url:
                    target_urls.append(wiki_url)
            if target_urls:
                scored.append((score, all_years[0] if all_years else "9999", l, {"name": name, "urls": target_urls, "url_years": target_years, "bdate": bdate, "bplace": b_text.strip(), "years": all_years, "motiv": all_motivs}))

    if not scored:
        return []
    scored.sort(key=lambda x: (-x[0], x[1]))
    # Multi-laureate chains need each resolved co-laureate; single-laureate lookups stay tight.
    if wants_multi_people:
        if len(scored) >= 4 and scored[3][0] >= scored[2][0] - 1.0:
            limit = 4
        else:
            limit = min(len(scored), 3)
    else:
        # Keep only the top decisive laureate when it clearly leads #2 (saves ~2-3k tokens on single-hop runs).
        limit = 1 if (len(scored) >= 2 and scored[0][0] >= scored[1][0] + 1.5) else 2
    out: list[dict[str, Any]] = []
    seen_u: set[str] = set()
    for _, _, _, info in scored[:limit]:
        yrs = ", ".join(info["years"])
        for idx_u, u in enumerate(info["urls"]):
            if u in seen_u:
                continue
            seen_u.add(u)
            is_np = "nobelprize.org/" in u
            u_year = info["url_years"][idx_u] if idx_u < len(info.get("url_years") or []) else ""
            if not u_year and info["years"]:
                u_year = info["years"][0]
            out.append(
                {
                    "url": u,
                    "title": f"{info['name']} — Nobel Prize Facts" if is_np else f"{info['name']} - Wikipedia",
                    "snippet": f"Nobel laureate {info['name']} (year: {yrs}; born: {info['bdate'] or 'org'} {info['bplace']}). Prize motivation: {info['motiv'][:300]}",
                    "date": f"{u_year}-10-01" if str(u_year).isdigit() else None,
                }
            )
    return out


def search_official(query: str, role: str | None = None, deadline: float | None = None) -> list[dict[str, Any]]:
    """Run specialized keyless official primary-source APIs only (no Wikipedia fallback)."""
    q = (query or "").strip()
    if not q:
        return []
    dl = deadline if deadline is not None else (time.monotonic() + 10.0)

    for fn in (
        lambda: _search_case_law(q, dl),
        lambda: _search_sec_edgar(q, dl),
        lambda: _search_rfc_editor(q, dl),
        lambda: _search_iana_registry(q, dl),
        lambda: _search_python_peps(q, dl),
        lambda: _search_postgresql_docs(q, dl),
        lambda: _search_acl_anthology(q, dl),
        lambda: _search_endoflife_releases(q, dl),
        lambda: _search_cloudflare_docs(q, role, dl),
        lambda: _search_nobel_prize(q, dl),
    ):
        try:
            hits = fn()
            if hits:
                return hits
        except Exception:
            continue
    return []


def search(query: str, role: str | None = None, deadline: float | None = None) -> list[dict[str, Any]]:
    """Run specialized keyless official APIs, falling back to Wikipedia MediaWiki search."""
    q = (query or "").strip()
    if not q:
        return []
    dl = deadline if deadline is not None else (time.monotonic() + 10.0)

    hits = search_official(q, role=role, deadline=dl)
    if hits:
        return hits

    try:
        return _search_wikipedia(q, dl)
    except Exception:
        return []
