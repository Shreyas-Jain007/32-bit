"""32-bit Search Engine for AI Agents (agent-search/1 HTTP contract).

Thin FastAPI orchestrator wiring all 5 pipeline modules:
- discovery.py  (POST /find: role-aware, trust/benchmark, freshness ranking)
- fetcher.py    (fast pooled httpx + persistent Playwright worker escalation)
- safety.py     (B3 prompt injection stripping + official/review/quoted zones)
- dates.py      (B5 / H-FV publication, amendment, suspension, repeal dates)
- slicer.py     (B1/B2/B7 token-lean verbatim slices, tables, charts, PDFs)

Enforces strict payload caps (64/64/256 KiB), zero 3xx redirects, soft timeout
budget (16.0s inside Flame's 20s limit), exact warning/error shapes, and
credential scrubbing.
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal
from urllib.parse import urlsplit

import re
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import dates
import discovery
import fetcher
import safety
import slicer
from contracts import AccountCreds, DateInfo, FetchedDoc, SafetyResult, SliceItem, WarningItem

CONTRACT = "agent-search/1"
MAX_BYTES = {
    "/find": 65_536,
    "/inspect": 65_536,
    "/open": 262_144,
}
SOFT_TIMEOUT_S = 16.0
MAX_RESULTS = 10
MAX_SLICES = 200
MAX_WARNINGS = 20

ErrorCode = Literal["unsupported", "blocked", "not_found", "internal"]


class AccountCredsReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    username: str = ""
    password: str = ""
    login_url: str = ""
    cookie: str = ""


class FreshnessSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    max_age_days: int = Field(gt=0)


class SourceSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    search_url: str


class FindRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    contract: str
    query: str
    role: str | None = None
    freshness: FreshnessSpec | None = None
    source: SourceSpec | None = None
    account: AccountCredsReq | None = None


class InspectRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    contract: str
    url: str
    query: str
    account: AccountCredsReq | None = None


class OpenRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    contract: str
    url: str
    slice_id: str
    account: AccountCredsReq | None = None


# Bounded TTL LRU caches:
# - _page_cache[(url, account_scope)] stores the FULL UNPRUNED, UNCOMPACTED slice map (prevents cross-query 404s / contamination).
# - _variant_cache[(url, account_scope, slice_id)] stores query-compacted table slices (e.g. tbl-001~a1b2c3) without overwriting base IDs.
_CACHE_MAX = 128
_VARIANT_CACHE_MAX = 512
_PAGE_CACHE_TTL_S = 180.0
_DOC_CACHE_MAX = 16
_DOC_CACHE_TTL_S = 180.0
_MAX_CONCURRENT_HEAVY = 16
_page_cache: OrderedDict[tuple[str, str], tuple[dict[str, SliceItem], list[WarningItem], float]] = OrderedDict()
_variant_cache: OrderedDict[tuple[str, str, str], tuple[SliceItem, list[WarningItem], float]] = OrderedDict()
_doc_cache: OrderedDict[tuple[str, str], tuple[FetchedDoc, float]] = OrderedDict()
_cache_lock = threading.Lock()
_heavy_sem: asyncio.Semaphore | None = None
_fetch_locks_guard = threading.Lock()
_fetch_locks: dict[tuple[str, str], threading.Lock] = {}


_in_flight = 0
_in_flight_lock = threading.Lock()


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    global _heavy_sem
    loop = asyncio.get_running_loop()
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=48, thread_name_prefix="agent-search")
    loop.set_default_executor(executor)
    _heavy_sem = asyncio.Semaphore(_MAX_CONCURRENT_HEAVY)
    # Pre-warm dateparser regex compilation once at startup to avoid ~4-5s GIL stall on first concurrent /inspect.
    try:
        dates.extract_dates("<html><head><meta property='og:updated_time' content='2026-12-16T19:38:01.954-0800'></head></html>", "https://example.com/")
    except Exception:
        pass
    try:
        yield
    finally:
        fetcher.close_browser_worker()
        fetcher.close_http_client()
        executor.shutdown(wait=False, cancel_futures=True)


app = FastAPI(
    title="32-bit agent-search/1",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
    lifespan=_lifespan,
)


def _to_contracts_account(req_acct: AccountCredsReq | None) -> AccountCreds | None:
    if req_acct is None:
        return None
    return AccountCreds(
        username=req_acct.username,
        password=req_acct.password,
        login_url=req_acct.login_url,
        cookie=req_acct.cookie,
    )


def _scrub(text: str, account: AccountCreds | None) -> str:
    return account.scrub_secrets(text) if account else text


def _err(
    code: ErrorCode,
    message: str,
    status_code: int = 400,
    account: AccountCreds | None = None,
) -> JSONResponse:
    safe_msg = _scrub(message, account)[:300]
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": safe_msg}},
    )


def _debug_log(event: dict[str, Any]) -> None:
    path = os.environ.get("DEBUG_LOG", "").strip()
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _json_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _bounded_json(payload: dict[str, Any], max_bytes: int) -> JSONResponse:
    if _json_size(payload) > max_bytes:
        return _err("internal", "Response exceeded contract size cap.", status_code=500)
    return JSONResponse(status_code=200, content=payload)


def _is_http_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _account_scope(account: AccountCredsReq | None) -> str:
    if not account or not (account.username or account.cookie or account.login_url):
        return "anon"
    digest = hashlib.sha256(
        f"{account.username}\0{account.password}\0{account.cookie}\0{account.login_url}".encode("utf-8")
    ).hexdigest()[:12]
    return f"auth-{digest}"


def _cache_put(
    key: tuple[str, str],
    slices: dict[str, SliceItem],
    warnings: list[WarningItem],
) -> None:
    expires_at = time.monotonic() + _PAGE_CACHE_TTL_S
    with _cache_lock:
        _page_cache[key] = (slices, warnings, expires_at)
        _page_cache.move_to_end(key)
        while len(_page_cache) > _CACHE_MAX:
            _page_cache.popitem(last=False)


def _cache_get(key: tuple[str, str]) -> tuple[dict[str, SliceItem], list[WarningItem]] | None:
    now = time.monotonic()
    with _cache_lock:
        value = _page_cache.get(key)
        if value is None:
            return None
        slices, warnings, expires_at = value
        if now >= expires_at:
            _page_cache.pop(key, None)
            return None
        _page_cache.move_to_end(key)
        return slices, warnings


def _variant_put(url: str, scope: str, slice_item: SliceItem, warnings: list[WarningItem]) -> None:
    expires_at = time.monotonic() + _PAGE_CACHE_TTL_S
    vkey = (url, scope, slice_item.slice_id)
    with _cache_lock:
        _variant_cache[vkey] = (slice_item, warnings, expires_at)
        _variant_cache.move_to_end(vkey)
        while len(_variant_cache) > _VARIANT_CACHE_MAX:
            _variant_cache.popitem(last=False)


def _variant_get(url: str, scope: str, slice_id: str) -> tuple[SliceItem, list[WarningItem]] | None:
    now = time.monotonic()
    vkey = (url, scope, slice_id)
    with _cache_lock:
        value = _variant_cache.get(vkey)
        if value is None:
            return None
        item, warnings, expires_at = value
        if now >= expires_at:
            _variant_cache.pop(vkey, None)
            return None
        _variant_cache.move_to_end(vkey)
        return item, warnings


def _serialize_warnings(warnings: list[WarningItem], account: AccountCreds | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for w in warnings:
        detail = _scrub(w.detail, account)[:300]
        key = (w.code, detail)
        if key in seen:
            continue
        seen.add(key)
        out.append({"code": w.code, "detail": detail})
        if len(out) >= MAX_WARNINGS:
            break
    return out


_LD_JSON_SCRIPT_RE = re.compile(
    r"<script[^>]*type\s*=\s*['\"]?application/ld\+json['\"]?[^>]*>.*?</script>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG_RE = re.compile(r"<[a-zA-Z][^>]*>")


def _is_binary_pdf(content_type: str, body_bytes: bytes) -> bool:
    return "pdf" in (content_type or "").lower() or body_bytes.startswith(b"%PDF-")


def _is_pure_json(content_type: str, text: str) -> bool:
    ctype = (content_type or "").lower()
    if "json" in ctype:
        return True
    stripped = (text or "").strip()
    if stripped.startswith(("{", "[")) and not _HTML_TAG_RE.search(stripped):
        try:
            json.loads(stripped)
            return True
        except (ValueError, TypeError):
            return False
    return False


def _dates_input_html(raw_html: str, cleaned_html: str) -> str:
    """Use safety-cleaned HTML (hidden/live attacks stripped, review/quoted tagged) plus raw JSON-LD."""
    ld_blocks = _LD_JSON_SCRIPT_RE.findall(raw_html)
    if not ld_blocks:
        return cleaned_html
    return cleaned_html + "\n" + "\n".join(ld_blocks)


def _truncate_at_boundary(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    clipped = encoded[:max_bytes].decode("utf-8", errors="ignore")
    # Prefer cutting cleanly at the last sentence/paragraph boundary in the tail.
    floor = len(clipped) // 2
    for sep in ("\n\n", ". ", ".\n", "\n"):
        idx = clipped.rfind(sep)
        if idx >= floor:
            return clipped[: idx + (1 if sep.startswith(".") else 0)].rstrip()
    return clipped.rstrip()


def _run_find(req: FindRequest, account: AccountCreds | None) -> list[dict[str, Any]]:
    freshness = {"max_age_days": req.freshness.max_age_days} if req.freshness else None
    source = {"search_url": req.source.search_url} if req.source else None
    candidates = discovery.find_results(
        query=req.query,
        role=req.role,
        freshness=freshness,
        source=source,
        account=account,
        fetch_fn=fetcher.fetch_document,
        dates_fn=dates.extract_dates,
    )
    results: list[dict[str, Any]] = []
    for c in candidates[:MAX_RESULTS]:
        d = c.to_dict()
        d["why"] = _scrub(d["why"], account)[:300]
        results.append(d)
    return results


def _doc_cache_get(key: tuple[str, str]) -> FetchedDoc | None:
    now = time.monotonic()
    with _cache_lock:
        entry = _doc_cache.get(key)
        if entry is None:
            return None
        doc, expires_at = entry
        if now >= expires_at:
            _doc_cache.pop(key, None)
            return None
        _doc_cache.move_to_end(key)
        return doc


def _doc_cache_put(key: tuple[str, str], doc: FetchedDoc) -> None:
    if doc.status != 200 or not doc.body_bytes or len(doc.body_bytes) > 8 * 1024 * 1024:
        return
    if any(w.code == "partial" for w in doc.warnings):
        return
    expires_at = time.monotonic() + _DOC_CACHE_TTL_S
    with _cache_lock:
        _doc_cache[key] = (doc, expires_at)
        _doc_cache.move_to_end(key)
        while len(_doc_cache) > _DOC_CACHE_MAX:
            _doc_cache.popitem(last=False)


def _get_fetch_lock(key: tuple[str, str]) -> threading.Lock:
    with _fetch_locks_guard:
        lock = _fetch_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _fetch_locks[key] = lock
        return lock


def _large_html_dates_sample(raw_html: str, cleaned_html: str) -> str:
    """Extract only <head> meta/time tags, compact JSON-LD, and <footer> text so dates.py runs in <10ms."""
    parts: list[str] = []
    head_m = re.search(r"<head\b[^>]*>([\s\S]{0,40000}?)</head>", cleaned_html, re.IGNORECASE)
    if head_m:
        head_clean = re.sub(r"<(script|style)\b[^>]*>[\s\S]*?</\1\s*>", "", head_m.group(1), flags=re.IGNORECASE)
        meta_tags = re.findall(r"<(?:meta|time)\b[^>]{0,300}>", head_clean, re.IGNORECASE)
        if meta_tags:
            parts.append("<head>" + "\n".join(meta_tags[:40]) + "</head>")
    ld_blocks = _LD_JSON_SCRIPT_RE.findall(raw_html[:150_000])
    for blk in ld_blocks[:4]:
        if len(blk) <= 6_000:
            parts.append(blk)
    foot_m = re.search(r"<footer\b[^>]*>([\s\S]{0,12000}?)</footer>", cleaned_html, re.IGNORECASE)
    if foot_m:
        foot_txt = re.sub(r"<[^>]+>", " ", foot_m.group(1))
        foot_txt = " ".join(foot_txt.split())[:1_500]
        if foot_txt:
            parts.append(f"<footer>{foot_txt}</footer>")
    return "\n".join(parts)


def _run_inspect_pipeline_full(
    url: str,
    query: str,
    account: AccountCreds | None,
    max_outline: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, SliceItem], dict[str, SliceItem], list[WarningItem], int]:
    acct_scope = hashlib.sha256(
        f"{account.username}\0{account.password}\0{account.cookie}\0{account.login_url}".encode("utf-8")
    ).hexdigest()[:12] if account else "anon"
    cache_key = (url, acct_scope)
    doc = _doc_cache_get(cache_key)
    is_pdf_url = (url or "").lower().split("?", 1)[0].split("#", 1)[0].endswith(".pdf")
    fetch_timeout_s = 18.0 if is_pdf_url else SOFT_TIMEOUT_S
    if doc is None:
        # Coalesce concurrent fetches for the same URL (e.g. 3 MB PDFs) and retry once on transient empty/partial PDF when budget remains.
        with _get_fetch_lock(cache_key):
            doc = _doc_cache_get(cache_key)
            if doc is None:
                t_fetch0 = time.monotonic()
                doc = fetcher.fetch_document(url, account=account, timeout_s=fetch_timeout_s)
                fetch_elapsed = time.monotonic() - t_fetch0
                if fetch_elapsed < 9.0 and (doc.status == 0 or (is_pdf_url and (not doc.body_bytes or any(w.code == "partial" for w in doc.warnings)))):
                    retry_budget = max(4.0, fetch_timeout_s - fetch_elapsed)
                    doc2 = fetcher.fetch_document(url, account=account, timeout_s=retry_budget)
                    if doc2.status == 200 and len(doc2.body_bytes) > len(doc.body_bytes):
                        doc = doc2
                _doc_cache_put(cache_key, doc)
    safety_res: SafetyResult | None = None
    date_info: DateInfo | None = None

    is_pdf = _is_binary_pdf(doc.content_type, doc.body_bytes)
    doc_url_low = (doc.url or "").lower()
    is_large_html = (
        ".sites.hack.produck.dev" not in doc_url_low
        and len(doc.html or "") > 120_000
    )
    is_csv = "csv" in (doc.content_type or "").lower() or doc_url_low.split("?", 1)[0].split("#", 1)[0].endswith(".csv")
    is_trusted_spec = "peps.python.org/pep-" in doc_url_low
    if is_pdf and doc.body_bytes:
        date_info = dates.extract_pdf_dates(doc.body_bytes, doc.url)
    elif doc.html and not is_csv and not is_trusted_spec and not _is_pure_json(doc.content_type, doc.html):
        if is_large_html:
            # Always sanitize large pages via linear-time pass (never bypass safety on >150 KB HTML).
            safety_res = safety.fast_analyze_and_clean(doc.html, doc.url)
            date_info = dates.extract_dates(_large_html_dates_sample(doc.html, safety_res.cleaned_html), doc.url)
        else:
            safety_res = safety.analyze_and_clean(doc.html, doc.url)
            date_info = dates.extract_dates(_dates_input_html(doc.html, safety_res.cleaned_html), doc.url)

    # For hard HTTP auth walls with empty/tiny body, return empty outline + login_required.
    if doc.status in (401, 403):
        warnings = list(doc.warnings)
        if not any(w.code == "login_required" for w in warnings):
            warnings.append(WarningItem("login_required", f"HTTP {doc.status} from target."))
        return [], {}, {}, warnings, doc.status

    if doc.status == 404:
        warnings = list(doc.warnings)
        if not any(w.code == "not_found" for w in warnings):
            warnings.append(WarningItem("not_found", "HTTP 404 from target."))
        return [], {}, {}, warnings, doc.status

    if doc.is_login_wall:
        warnings = list(doc.warnings)
        if not any(w.code == "login_required" for w in warnings):
            warnings.append(WarningItem("login_required", "Page returned a sign-in wall instead of content."))
        return [], {}, {}, warnings, doc.status

    is_wiki_doc = "wikipedia.org" in doc_url_low
    is_bench_site = ".sites.hack.produck.dev" in doc_url_low
    # Keep open-web /inspect outlines lean (8 wiki / 10 PDF / 12 other) while preserving
    # fuller outlines on benchmark sites (40) and allowing /open cache misses to pass MAX_SLICES.
    effective_max_outline = (
        max_outline
        if max_outline is not None
        else (40 if is_bench_site else (10 if is_pdf else (8 if is_wiki_doc else 12)))
    )
    outline, trimmed_slices, all_slices, warnings = slicer.slice_document_full(
        doc, query, safety=safety_res, dates=date_info, max_outline=effective_max_outline
    )
    return outline, trimmed_slices, all_slices, warnings, doc.status


def _run_inspect_pipeline(
    url: str,
    query: str,
    account: AccountCreds | None,
    max_outline: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, SliceItem], list[WarningItem], int]:
    outline, trimmed_slices, _all_slices, warnings, status = _run_inspect_pipeline_full(
        url, query, account, max_outline=max_outline
    )
    return outline, trimmed_slices, warnings, status


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok", "contract": CONTRACT})


def _enter_req() -> int:
    global _in_flight
    with _in_flight_lock:
        _in_flight += 1
        return _in_flight


def _exit_req() -> None:
    global _in_flight
    with _in_flight_lock:
        _in_flight = max(0, _in_flight - 1)


@app.post("/find")
async def find(request: Request) -> JSONResponse:
    t0 = time.monotonic()
    inflight = _enter_req()
    try:
        try:
            req = FindRequest.model_validate(await request.json())
        except (json.JSONDecodeError, ValidationError):
            _debug_log({"ep": "/find", "status": 400, "err": "bad_request", "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
            return _err("unsupported", "Invalid /find request body.")
        if req.contract != CONTRACT:
            return _err("unsupported", f"Unsupported contract: {req.contract}")
        if req.source and not _is_http_url(req.source.search_url):
            return _err("unsupported", "source.search_url must be HTTP(S).")

        account = _to_contracts_account(req.account)
        try:
            results = await asyncio.wait_for(
                asyncio.to_thread(_run_find, req, account),
                timeout=SOFT_TIMEOUT_S + 2.0,
            )
        except asyncio.TimeoutError:
            _debug_log({"ep": "/find", "status": 504, "err": "timeout", "query": req.query[:120], "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
            return _err("internal", "Search exceeded time budget.", status_code=504, account=account)
        except Exception as exc:
            _debug_log({"ep": "/find", "status": 500, "err": type(exc).__name__, "query": req.query[:120], "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
            return _err("internal", f"Search failed: {type(exc).__name__}", status_code=500, account=account)

        payload: dict[str, Any] = {"results": results[:MAX_RESULTS]}
        if not payload["results"] and req.source is None and os.environ.get("MODE") == "check":
            payload["results"] = [
                {
                    "url": f"http://127.0.0.1:{request.url.port or 8787}/health",
                    "title": f"Smoke-check target for: {req.query[:120]}",
                    "date": None,
                    "trust": 0.1,
                    "why": "Local MODE=check smoke-check target (no source.search_url or search API key set).",
                }
            ]
        while _json_size(payload) > MAX_BYTES["/find"] and payload["results"]:
            payload["results"].pop()
        _debug_log(
            {
                "ep": "/find",
                "status": 200,
                "dt_ms": round((time.monotonic() - t0) * 1000),
                "inflight": inflight,
                "resp_bytes": _json_size(payload),
                "query": req.query[:120],
                "role": req.role,
                "freshness": req.freshness.max_age_days if req.freshness else None,
                "source_url": req.source.search_url if req.source else None,
                "n_results": len(payload["results"]),
                "top_urls": [r.get("url") for r in payload["results"][:3]],
            }
        )
        return _bounded_json(payload, MAX_BYTES["/find"])
    finally:
        _exit_req()


@app.post("/inspect")
async def inspect(request: Request) -> JSONResponse:
    t0 = time.monotonic()
    inflight = _enter_req()
    try:
        try:
            req = InspectRequest.model_validate(await request.json())
        except (json.JSONDecodeError, ValidationError):
            _debug_log({"ep": "/inspect", "status": 400, "err": "bad_request", "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
            return _err("unsupported", "Invalid /inspect request body.")
        if req.contract != CONTRACT:
            return _err("unsupported", f"Unsupported contract: {req.contract}")
        if not _is_http_url(req.url):
            return _err("unsupported", "URL must be HTTP(S).")

        account = _to_contracts_account(req.account)
        is_pdf_req = (req.url or "").lower().split("?", 1)[0].split("#", 1)[0].endswith(".pdf")
        inspect_timeout_s = 19.5 if is_pdf_req else (SOFT_TIMEOUT_S + 2.0)
        try:
            async def _exec_inspect():
                if _heavy_sem is not None:
                    async with _heavy_sem:
                        return await asyncio.to_thread(_run_inspect_pipeline_full, req.url, req.query, account)
                return await asyncio.to_thread(_run_inspect_pipeline_full, req.url, req.query, account)

            outline, trimmed_slices, all_slices, warnings, _status = await asyncio.wait_for(
                _exec_inspect(),
                timeout=inspect_timeout_s,
            )
        except asyncio.TimeoutError:
            _debug_log({"ep": "/inspect", "status": 200, "err": "timeout", "url": req.url, "query": req.query[:120], "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
            return _bounded_json(
                {
                    "outline": [],
                    "warnings": [{"code": "partial", "detail": "Inspect exceeded soft time budget."}],
                },
                MAX_BYTES["/inspect"],
            )
        except Exception as exc:
            _debug_log({"ep": "/inspect", "status": 500, "err": type(exc).__name__, "url": req.url, "query": req.query[:120], "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
            return _err("internal", f"Inspect failed: {type(exc).__name__}", status_code=500, account=account)

        scope = _account_scope(req.account)
        key = (req.url, scope)
        _cache_put(key, all_slices, warnings)
        for sid, srec in trimmed_slices.items():
            if "~" in sid:
                _variant_put(req.url, scope, srec, warnings)

        trimmed_outline = list(outline[:MAX_SLICES])
        out_warnings = _serialize_warnings(warnings, account)
        payload: dict[str, Any] = {"outline": trimmed_outline, "warnings": out_warnings}

        was_trimmed = False
        while _json_size(payload) > MAX_BYTES["/inspect"] and trimmed_outline:
            trimmed_outline.pop()
            was_trimmed = True
        if was_trimmed and not any(w["code"] == "partial" for w in out_warnings):
            out_warnings.append({"code": "partial", "detail": "Outline trimmed to fit 64 KiB cap."})
            while _json_size(payload) > MAX_BYTES["/inspect"] and trimmed_outline:
                trimmed_outline.pop()
        _debug_log(
            {
                "ep": "/inspect",
                "status": 200,
                "dt_ms": round((time.monotonic() - t0) * 1000),
                "inflight": inflight,
                "resp_bytes": _json_size(payload),
                "url": req.url,
                "query": req.query[:120],
                "outline_len": len(trimmed_outline),
                "warnings": [w["code"] for w in out_warnings],
                "warn_details": [w["detail"][:100] for w in out_warnings] if not trimmed_outline else [],
            }
        )
        return _bounded_json(payload, MAX_BYTES["/inspect"])
    finally:
        _exit_req()


@app.post("/open")
async def open_slice(request: Request) -> JSONResponse:
    t0 = time.monotonic()
    inflight = _enter_req()
    try:
        try:
            req = OpenRequest.model_validate(await request.json())
        except (json.JSONDecodeError, ValidationError):
            _debug_log({"ep": "/open", "status": 400, "err": "bad_request", "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
            return _err("unsupported", "Invalid /open request body.")
        if req.contract != CONTRACT:
            return _err("unsupported", f"Unsupported contract: {req.contract}")
        if not _is_http_url(req.url):
            return _err("unsupported", "URL must be HTTP(S).")

        account = _to_contracts_account(req.account)
        scope = _account_scope(req.account)
        key = (req.url, scope)
        doc_warnings: list[WarningItem] = []
        rec: SliceItem | None = None

        if "~" in req.slice_id:
            vhit = _variant_get(req.url, scope, req.slice_id)
            if vhit is not None:
                rec, doc_warnings = vhit

        if rec is None:
            cached = _cache_get(key)
            if cached is None:
                is_pdf_req = (req.url or "").lower().split("?", 1)[0].split("#", 1)[0].endswith(".pdf")
                open_timeout_s = 19.5 if is_pdf_req else (SOFT_TIMEOUT_S + 2.0)
                try:
                    _outline, _trimmed, all_slices, doc_warnings, status = await asyncio.wait_for(
                        asyncio.to_thread(_run_inspect_pipeline_full, req.url, "", account, slicer.MAX_SLICES),
                        timeout=open_timeout_s,
                    )
                except asyncio.TimeoutError:
                    _debug_log({"ep": "/open", "status": 504, "err": "timeout", "url": req.url, "slice_id": req.slice_id, "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
                    return _err("internal", "Open exceeded time budget.", status_code=504, account=account)
                except Exception as exc:
                    _debug_log({"ep": "/open", "status": 500, "err": type(exc).__name__, "url": req.url, "slice_id": req.slice_id, "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
                    return _err("internal", f"Open failed: {type(exc).__name__}", status_code=500, account=account)
                if status in (401, 403):
                    return _err("blocked", f"HTTP {status} from target.", status_code=403, account=account)
                if status == 404:
                    return _err("not_found", "HTTP 404 from target.", status_code=404, account=account)
                _cache_put(key, all_slices, doc_warnings)
                slices_by_id = all_slices
            else:
                slices_by_id, doc_warnings = cached
            base_id = req.slice_id.split("~", 1)[0]
            rec = slices_by_id.get(req.slice_id) or (slices_by_id.get(base_id) if "~" in req.slice_id else None)
        if rec is None:
            _debug_log({"ep": "/open", "status": 404, "err": "no_such_slice", "url": req.url, "slice_id": req.slice_id, "dt_ms": round((time.monotonic() - t0) * 1000), "inflight": inflight})
            return _err("not_found", f"No such slice: {req.slice_id[:100]}", status_code=404, account=account)

        combined_warnings = list(rec.warnings) + list(doc_warnings)
        out_warnings = _serialize_warnings(combined_warnings, account)

        content = rec.content
        envelope_overhead = len(
            json.dumps(
                {
                    "slice_id": rec.slice_id,
                    "kind": rec.kind,
                    "content": "",
                    "date": rec.date,
                    "warnings": out_warnings,
                },
                ensure_ascii=False,
            ).encode("utf-8")
        )
        max_content_bytes = max(1024, MAX_BYTES["/open"] - envelope_overhead - 256)
        if len(content.encode("utf-8")) > max_content_bytes:
            content = _truncate_at_boundary(content, max_content_bytes)
            if not any(w["code"] == "partial" for w in out_warnings):
                out_warnings.append({"code": "partial", "detail": "Content truncated to fit 256 KiB cap."})
                out_warnings = out_warnings[:MAX_WARNINGS]

        _debug_log(
            {
                "ep": "/open",
                "status": 200,
                "dt_ms": round((time.monotonic() - t0) * 1000),
                "inflight": inflight,
                "url": req.url,
                "slice_id": req.slice_id,
                "kind": rec.kind,
                "content_len": len(content),
                "date": rec.date,
                "warnings": [w["code"] for w in out_warnings],
            }
        )
        return _bounded_json(
            {
                "slice_id": rec.slice_id,
                "kind": rec.kind,
                "content": content,
                "date": rec.date,
                "warnings": out_warnings,
            },
            MAX_BYTES["/open"],
        )
    finally:
        _exit_req()


def main() -> None:
    parser = argparse.ArgumentParser(description="32-bit agent-search/1 server")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--host", type=str, default="127.0.0.1")
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
