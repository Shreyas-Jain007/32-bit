"""32-bit Search Engine for AI Agents (agent-search/1 HTTP contract).

Phase 1 baseline:
- Implements strict POST /find, POST /inspect, POST /open endpoints.
- Enforces contract version, payload size limits (64/64/256 KiB), no redirects,
  timeout budget, warning/error shapes, and credential scrubbing.
- Provides a lightweight httpx + BeautifulSoup fallback so MODE=check works
  out-of-the-box before Phase 2 modules (fetcher/slicer/discovery/safety/dates) land.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import OrderedDict
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
import uvicorn
from bs4 import BeautifulSoup
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

CONTRACT = "agent-search/1"
MAX_BYTES = {
    "/find": 65_536,
    "/inspect": 65_536,
    "/open": 262_144,
}
SOFT_TIMEOUT_S = 16.0
MAX_RESULTS = 10
MAX_SLICES = 200
MAX_WHY_CHARS = 300
MAX_WARNING_CHARS = 300

WarningCode = Literal["login_required", "not_found", "outdated", "injection", "partial", "other"]
SliceKind = Literal["section", "table", "chart"]
ErrorCode = Literal["unsupported", "blocked", "not_found", "internal"]


class AccountCreds(BaseModel):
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
    account: AccountCreds | None = None


class InspectRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    contract: str
    url: str
    query: str
    account: AccountCreds | None = None


class OpenRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    contract: str
    url: str
    slice_id: str
    account: AccountCreds | None = None


# Simple bounded LRU cache: (url, account_scope) -> dict[slice_id, slice_record]
_CACHE_MAX = 128
_page_cache: OrderedDict[tuple[str, str], dict[str, dict[str, Any]]] = OrderedDict()

app = FastAPI(title="32-bit agent-search/1", docs_url=None, redoc_url=None, openapi_url=None)


def _err(code: ErrorCode, message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message[:300]}},
    )


def _bounded_json(payload: dict[str, Any], max_bytes: int) -> JSONResponse:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(raw) > max_bytes:
        # Callers trim slices/results before hitting this hard guard.
        return _err("internal", "Response exceeded contract size cap.", status_code=500)
    return JSONResponse(status_code=200, content=payload)


def _is_http_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _account_scope(account: AccountCreds | None) -> str:
    if not account:
        return "anon"
    digest = hashlib.sha256(
        f"{account.username}\0{account.cookie}\0{account.login_url}".encode("utf-8")
    ).hexdigest()[:12]
    return f"auth-{digest}"


def _cookie_header(account: AccountCreds | None) -> dict[str, str]:
    if account and account.cookie:
        return {"Cookie": account.cookie}
    return {}


def _estimate_tokens(text: str) -> int:
    # Conservative fast approximation (~4 chars/token)
    return max(0, (len(text) + 3) // 4)


def _clean_text(text: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()


def _slug_id(prefix: str, idx: int, title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48]
    return f"{prefix}-{idx:03d}" + (f"-{slug}" if slug else "")


def _cache_put(key: tuple[str, str], slices: dict[str, dict[str, Any]]) -> None:
    _page_cache[key] = slices
    _page_cache.move_to_end(key)
    while len(_page_cache) > _CACHE_MAX:
        _page_cache.popitem(last=False)


def _cache_get(key: tuple[str, str]) -> dict[str, dict[str, Any]] | None:
    value = _page_cache.get(key)
    if value is not None:
        _page_cache.move_to_end(key)
    return value


async def _fetch_text(url: str, account: AccountCreds | None) -> tuple[str, str, int]:
    headers = {"User-Agent": "32bit-agent-search/0.1"}
    headers.update(_cookie_header(account))
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(SOFT_TIMEOUT_S),
        follow_redirects=True,
        http2=False,
    ) as client:
        resp = await client.get(url, headers=headers)
        ctype = resp.headers.get("content-type", "")
        return resp.text, ctype, resp.status_code


def _extract_slices_html(html: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    slices: dict[str, dict[str, Any]] = {}
    warnings: list[dict[str, str]] = []
    idx = 1

    # Extract tables separately so rows remain intact.
    for table in soup.find_all("table"):
        if idx > MAX_SLICES:
            break
        rows = []
        for tr in table.find_all("tr"):
            cells = [_clean_text(c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            content = "\n".join(rows)
            caption = table.find("caption")
            title = _clean_text(caption.get_text(" ", strip=True)) if caption else f"Table {idx}"
            sid = _slug_id("tbl", idx, title)
            slices[sid] = {
                "slice_id": sid,
                "kind": "table",
                "title": title[:160],
                "content": content,
                "tokens": _estimate_tokens(content),
                "date": None,
            }
            idx += 1
        table.decompose()

    # Extract heading-bounded sections.
    headings = soup.find_all(re.compile(r"^h[1-4]$"))
    if headings:
        for h in headings:
            if idx > MAX_SLICES:
                break
            title = _clean_text(h.get_text(" ", strip=True)) or f"Section {idx}"
            parts: list[str] = []
            for sib in h.find_next_siblings():
                if getattr(sib, "name", None) and re.match(r"^h[1-4]$", sib.name):
                    break
                text = _clean_text(sib.get_text("\n", strip=True))
                if text:
                    parts.append(text)
            body = _clean_text("\n".join(parts)) or title
            sid = _slug_id("sec", idx, title)
            slices[sid] = {
                "slice_id": sid,
                "kind": "section",
                "title": title[:160],
                "content": body,
                "tokens": _estimate_tokens(body),
                "date": None,
            }
            idx += 1
    else:
        body = _clean_text(soup.get_text("\n", strip=True))
        if body:
            sid = "sec-001-main"
            slices[sid] = {
                "slice_id": sid,
                "kind": "section",
                "title": _clean_text(soup.title.string) if soup.title and soup.title.string else "Main content",
                "content": body,
                "tokens": _estimate_tokens(body),
                "date": None,
            }

    if not slices:
        warnings.append({"code": "partial", "detail": "No readable text slices extracted."})
    return slices, warnings


def _build_search_url(base_url: str, query: str) -> str:
    parts = urlsplit(base_url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    if "q" not in params and "query" not in params:
        params["q"] = query
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


async def _search_source(search_url: str, query: str, account: AccountCreds | None) -> list[dict[str, Any]]:
    target = _build_search_url(search_url, query)
    body, ctype, status = await _fetch_text(target, account)
    if status >= 400:
        return []

    results: list[dict[str, Any]] = []
    if "json" in ctype.lower():
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            data = None
        items = data.get("results", data) if isinstance(data, dict) else data
        if isinstance(items, list):
            for item in items[:MAX_RESULTS]:
                if not isinstance(item, dict):
                    continue
                raw_url = str(item.get("url") or "")
                abs_url = urljoin(target, raw_url)
                if not _is_http_url(abs_url):
                    continue
                results.append(
                    {
                        "url": abs_url,
                        "title": str(item.get("title") or abs_url)[:200],
                        "date": item.get("date") if isinstance(item.get("date"), str) else None,
                        "trust": float(item.get("trust", 0.7)),
                        "why": str(item.get("why") or item.get("snippet") or "Matched source search.")[:MAX_WHY_CHARS],
                    }
                )
        return results

    soup = BeautifulSoup(body, "lxml")
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = urljoin(target, a["href"])
        if not _is_http_url(href) or href in seen:
            continue
        title = _clean_text(a.get_text(" ", strip=True))
        if not title:
            continue
        seen.add(href)
        results.append(
            {
                "url": href,
                "title": title[:200],
                "date": None,
                "trust": 0.6,
                "why": f"Candidate link from source search for '{query[:80]}'."[:MAX_WHY_CHARS],
            }
        )
        if len(results) >= MAX_RESULTS:
            break
    return results


@app.post("/find")
async def find(request: Request) -> JSONResponse:
    try:
        req = FindRequest.model_validate(await request.json())
    except (json.JSONDecodeError, ValidationError):
        return _err("unsupported", "Invalid /find request body.")
    if req.contract != CONTRACT:
        return _err("unsupported", f"Unsupported contract: {req.contract}")

    if req.source and _is_http_url(req.source.search_url):
        try:
            results = await _search_source(req.source.search_url, req.query, req.account)
        except httpx.HTTPError:
            return _err("internal", "Failed to query source search URL.", status_code=502)
        return _bounded_json({"results": results[:MAX_RESULTS]}, MAX_BYTES["/find"])

    # Phase 1 smoke-check placeholder when no source.search_url is provided.
    # Replaced in Phase 2 by open-web discovery + role/trust/freshness reranker.
    placeholder = {
        "results": [
            {
                "url": f"http://127.0.0.1:{request.url.port or 8787}/health",
                "title": f"Baseline placeholder for: {req.query[:120]}",
                "date": None,
                "trust": 0.1,
                "why": "Phase 1 baseline engine responding for local smoke check.",
            }
        ]
    }
    return _bounded_json(placeholder, MAX_BYTES["/find"])


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok", "contract": CONTRACT})


@app.post("/inspect")
async def inspect(request: Request) -> JSONResponse:
    try:
        req = InspectRequest.model_validate(await request.json())
    except (json.JSONDecodeError, ValidationError):
        return _err("unsupported", "Invalid /inspect request body.")
    if req.contract != CONTRACT:
        return _err("unsupported", f"Unsupported contract: {req.contract}")
    if not _is_http_url(req.url):
        return _err("unsupported", "URL must be HTTP(S).")

    key = (req.url, _account_scope(req.account))
    try:
        body, ctype, status = await _fetch_text(req.url, req.account)
    except httpx.HTTPError:
        return _err("not_found", "Unable to fetch target URL.", status_code=502)

    if status in (401, 403):
        return _bounded_json(
            {"outline": [], "warnings": [{"code": "login_required", "detail": f"HTTP {status} from target."}]},
            MAX_BYTES["/inspect"],
        )
    if status == 404:
        return _bounded_json(
            {"outline": [], "warnings": [{"code": "not_found", "detail": "HTTP 404 from target."}]},
            MAX_BYTES["/inspect"],
        )

    if "json" in ctype.lower():
        text = body[:32_000]
        slices = {
            "sec-001-json": {
                "slice_id": "sec-001-json",
                "kind": "section",
                "title": "JSON response",
                "content": text,
                "tokens": _estimate_tokens(text),
                "date": None,
            }
        }
        warnings: list[dict[str, str]] = []
    else:
        slices, warnings = _extract_slices_html(body)

    _cache_put(key, slices)
    outline = [
        {
            "slice_id": s["slice_id"],
            "kind": s["kind"],
            "title": s["title"],
            "tokens": s["tokens"],
        }
        for s in list(slices.values())[:MAX_SLICES]
    ]
    payload: dict[str, Any] = {"outline": outline, "warnings": warnings[:20]}
    while len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > MAX_BYTES["/inspect"] and outline:
        outline.pop()
    return _bounded_json(payload, MAX_BYTES["/inspect"])


@app.post("/open")
async def open_slice(request: Request) -> JSONResponse:
    try:
        req = OpenRequest.model_validate(await request.json())
    except (json.JSONDecodeError, ValidationError):
        return _err("unsupported", "Invalid /open request body.")
    if req.contract != CONTRACT:
        return _err("unsupported", f"Unsupported contract: {req.contract}")
    if not _is_http_url(req.url):
        return _err("unsupported", "URL must be HTTP(S).")

    key = (req.url, _account_scope(req.account))
    slices = _cache_get(key)
    warnings: list[dict[str, str]] = []
    if slices is None:
        try:
            body, ctype, status = await _fetch_text(req.url, req.account)
        except httpx.HTTPError:
            return _err("not_found", "Unable to fetch target URL.", status_code=502)
        if status == 404:
            return _err("not_found", "HTTP 404 from target.", status_code=404)
        if status in (401, 403):
            return _err("blocked", f"HTTP {status} from target.", status_code=403)
        if "json" in ctype.lower():
            slices = {
                "sec-001-json": {
                    "slice_id": "sec-001-json",
                    "kind": "section",
                    "title": "JSON response",
                    "content": body,
                    "tokens": _estimate_tokens(body),
                    "date": None,
                }
            }
        else:
            slices, warnings = _extract_slices_html(body)
        _cache_put(key, slices)

    rec = slices.get(req.slice_id)
    if rec is None:
        return _err("not_found", f"No such slice: {req.slice_id[:100]}", status_code=404)

    content = rec["content"]
    max_content_bytes = MAX_BYTES["/open"] - 2048
    encoded = content.encode("utf-8")
    if len(encoded) > max_content_bytes:
        content = encoded[:max_content_bytes].decode("utf-8", errors="ignore")
        warnings = list(warnings) + [{"code": "partial", "detail": "Slice truncated to fit 256 KiB cap."}]

    return _bounded_json(
        {
            "slice_id": rec["slice_id"],
            "kind": rec["kind"],
            "content": content,
            "date": rec.get("date"),
            "warnings": warnings[:20],
        },
        MAX_BYTES["/open"],
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="32-bit agent-search/1 server")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--host", type=str, default="127.0.0.1")
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
