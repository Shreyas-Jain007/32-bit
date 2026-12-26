"""Fast HTTP fetcher with selective Playwright escalation (Lane 1 — Tanush).

Key guarantees:
- Static HTML, PDFs, JSON, and plain text take the pooled httpx fast path (no browser).
- Follows redirects (including meta-refresh) manually so account cookies are strictly
  stripped on cross-origin hops while preserving same-origin Set-Cookie chains.
- Single quick retry on transient 502/503/504 or connection resets when budget allows.
- Escalates to Playwright only for SPA/thin shells, JS pagination/load-more/scroll,
  XHR-backed threads (e.g. B4-1), or interactive login forms.
- Blocks heavy non-text assets (image, media, font) in Playwright for faster renders.
- Filters noisy analytics/telemetry XHRs and detects XHR-level 401/403 auth walls.
- Scrubs account credentials/cookies from all logs and warning details.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from contracts import AccountCreds, FetchedDoc, WarningItem

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; 32-bit-agent-search/1.0)",
    "Accept": "text/html,application/xhtml+xml,application/json,application/pdf;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

MAX_REDIRECTS = 5
MAX_BODY_BYTES = 10 * 1024 * 1024  # 10 MiB safety cap
MAX_XHR_PAYLOADS = 20
MAX_XHR_TOTAL_BYTES = 512 * 1024  # 512 KiB total collected XHR JSON
MAX_LOAD_MORE_CLICKS = 6
MAX_SCROLL_PASSES = 2
TRANSIENT_STATUSES = frozenset({429, 502, 503, 504})
BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font"})
BINARY_MIME_PREFIXES = ("image/", "audio/", "video/", "font/")
BINARY_MIME_EXACT = frozenset(
    {
        "application/octet-stream",
        "application/zip",
        "application/gzip",
        "application/x-tar",
        "application/x-7z-compressed",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
)
MAX_WATCH_ENTRIES = 256

# Local cached Chromium binary (this host has chromium-1260, not headless_shell)
LOCAL_CHROMIUM_PATH = Path(
    "/home/oliver-petrovsky/.cache/ms-playwright/chromium-1260/chrome-linux64/chrome"
)

_LOGIN_PHRASE_RE = re.compile(
    r"(?i)\b("
    r"sign in to continue|"
    r"log in to continue|"
    r"sign in to view|"
    r"log in to view|"
    r"please sign in|"
    r"please log in|"
    r"authentication required|"
    r"members only|"
    r"you must be logged in|"
    r"you must sign in|"
    r"login required"
    r")\b"
)

_SPA_ROOT_RE = re.compile(
    r'(?i)(?:id=["\'](?:root|app|__next|__nuxt|svelte|replies|comments)["\']|data-reactroot|\bng-app\b)'
)

_DEFERRED_MARKER_RE = re.compile(
    r"(?i)("
    r"data-load-more|"
    r"load more replies|"
    r"show (?:\d+\s+)?more replies|"
    r"show all replies|"
    r"view (?:all\s+)?\d*\s*replies|"
    r"view comments|"
    r"expand thread|"
    r"data-fetch-url|"
    r"\bhx-get=|"
    r"enable javascript|"
    r"javascript is required"
    r")"
)

_LOAD_MORE_BUTTON_RE = re.compile(
    r"(?i)^(?:"
    r"load\s+(?:\d+\s+)?more(?:\s+(?:replies|comments|results|posts|items))?|"
    r"show\s+(?:\d+\s+)?more(?:\s+(?:replies|comments|results|posts|items))?|"
    r"more\s+(?:replies|comments)|"
    r"show\s+all\s+(?:replies|comments)|"
    r"view\s+(?:all\s+)?\d+\s+(?:replies|comments)|"
    r"view\s+comments|"
    r"expand\s+thread(?:\s*\(\d+\))?|"
    r"load\s+next|next\s+page|next\s*[›»→]"
    r")$"
)

_DANGEROUS_BUTTON_RE = re.compile(
    r"(?i)\b(log\s*out|sign\s*out|delete|remove|deactivate|unsubscribe|buy|checkout|purchase|pay\s+now|send\s+message)\b"
)

_SOFT_404_RE = re.compile(
    r"(?i)\b(404\s+not\s+found|page\s+not\s+found|this\s+page\s+(?:doesn't|does\s+not)\s+exist|"
    r"we\s+couldn't\s+find\s+(?:that|this)\s+page|error\s+404|nothing\s+found\s+here)\b"
)

_NOISY_XHR_RE = re.compile(
    r"(?i)/(?:analytics|telemetry|metrics|beacon|track(?:ing)?|collect|pixel|log(?:s|ging)?|heartbeat|healthz?)(?:/|\?|$)"
)

_META_REFRESH_RE = re.compile(
    r"""(?is)<meta[^>]+http-equiv=["']?refresh["']?[^>]+content=["']?\s*\d+\s*;\s*url=([^"'\s>]+)"""
)

_META_CHARSET_RE = re.compile(
    r"""(?is)<meta[^>]+charset=["']?([a-zA-Z0-9._-]+)"""
)

_REPLY_COUNT_RE = re.compile(r"(?i)\b(\d{1,4})\s+replies\b")
_REPLY_NODE_RE = re.compile(r"(?i)\b(?:reply|comment|post-body|message-item)\b")

# Thread-safe shared httpx client for TCP/TLS keep-alive pooling (B8 speed win).
_HTTP_CLIENT_LOCK = threading.Lock()
_SHARED_HTTP_CLIENT: httpx.Client | None = None

# Bounded LRU cache for lightweight page-change detection (B8 bonus).
_WATCH_LOCK = threading.Lock()
_WATCH_HASHES: OrderedDict[str, str] = OrderedDict()


def close_http_client() -> None:
    """Close the shared httpx client pool cleanly (useful for shutdown/tests)."""
    global _SHARED_HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _SHARED_HTTP_CLIENT is not None and not _SHARED_HTTP_CLIENT.is_closed:
            _SHARED_HTTP_CLIENT.close()
        _SHARED_HTTP_CLIENT = None


def check_page_changed(url: str, html: str) -> tuple[bool, str | None, str]:
    """Compare normalized visible text SHA-256 against the last seen snapshot for URL.

    Returns ``(changed, previous_hash, current_hash)``.
    First time a URL is seen returns ``(False, None, current_hash)``.
    """
    normalized = " ".join(_extract_visible_text(html).split())
    cur_hash = hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()
    with _WATCH_LOCK:
        prev_hash = _WATCH_HASHES.get(url)
        _WATCH_HASHES[url] = cur_hash
        _WATCH_HASHES.move_to_end(url)
        while len(_WATCH_HASHES) > MAX_WATCH_ENTRIES:
            _WATCH_HASHES.popitem(last=False)
    if prev_hash is None:
        return (False, None, cur_hash)
    return (prev_hash != cur_hash, prev_hash, cur_hash)


def _get_http_client() -> httpx.Client:
    global _SHARED_HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
            _SHARED_HTTP_CLIENT = httpx.Client(
                headers=DEFAULT_HEADERS,
                follow_redirects=False,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        return _SHARED_HTTP_CLIENT


def _clean_content_type(raw: str | None) -> str:
    if not raw:
        return ""
    return raw.split(";", 1)[0].strip().lower()


def _charset_from_header(raw: str | None) -> str | None:
    if not raw or "charset=" not in raw.lower():
        return None
    m = re.search(r"(?i)charset=([a-zA-Z0-9._-]+)", raw)
    return m.group(1).strip() if m else None


def _decode_body(body: bytes, header_ctype: str | None) -> str:
    """Decode bytes using Content-Type charset, then <meta charset>, then UTF-8."""
    enc = _charset_from_header(header_ctype)
    if not enc:
        head = body[:2048].decode("ascii", errors="ignore")
        m = _META_CHARSET_RE.search(head)
        if m:
            enc = m.group(1).strip()
    enc = enc or "utf-8"
    try:
        return body.decode(enc, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _is_http_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _scrub(text: str, account: AccountCreds | None) -> str:
    if account:
        return account.scrub_secrets(text)
    return text


def _extract_visible_text(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["script", "style", "noscript", "template"]):
        tag.decompose()
    return soup.get_text(" ", strip=True)


def _parse_cookie_header(cookie_header: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for chunk in cookie_header.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        if name:
            cookies[name] = value.strip()
    return cookies


def _merge_cookie_headers(base: dict[str, str], set_cookie_values: list[str]) -> dict[str, str]:
    """Update a simple same-origin cookie dict from Set-Cookie response headers."""
    merged = dict(base)
    for sc in set_cookie_values:
        first_pair = sc.split(";", 1)[0].strip()
        if "=" in first_pair:
            name, value = first_pair.split("=", 1)
            name = name.strip()
            if name:
                merged[name] = value.strip()
    return merged


def _is_pdf(url: str, content_type: str, body: bytes) -> bool:
    if content_type == "application/pdf":
        return True
    if body.startswith(b"%PDF-"):
        return True
    return urlsplit(url).path.lower().endswith(".pdf")


def _is_json(content_type: str) -> bool:
    return content_type == "application/json" or content_type.endswith("+json")


def _is_plain_text(content_type: str) -> bool:
    return content_type in ("text/plain", "text/markdown", "text/csv")


def _is_binary_non_pdf(content_type: str, body: bytes) -> bool:
    if content_type.startswith(BINARY_MIME_PREFIXES) or content_type in BINARY_MIME_EXACT:
        return True
    if body and not body.startswith(b"%PDF-") and b"\x00" in body[:512]:
        return True
    return False


def _looks_like_soft_404(status: int, html: str) -> bool:
    """Detect HTTP 200 error pages ('404 Not Found') without flagging real articles."""
    if status != 200 or not html:
        return False
    visible = _extract_visible_text(html)
    if len(visible.split()) > 120:
        return False
    return bool(_SOFT_404_RE.search(visible))


def _looks_like_json_body(text: str) -> bool:
    stripped = text.lstrip()
    return bool(stripped) and stripped[0] in ("{", "[")


def _has_form_login(account: AccountCreds | None) -> bool:
    return bool(account and account.login_url and account.username and account.password)


def _looks_like_login_wall(status: int, html: str) -> bool:
    """Detect HTTP 401/403 or fake HTTP 200 sign-in shells without flagging normal articles."""
    if status in (401, 403):
        return True
    if not html:
        return False

    visible = _extract_visible_text(html)
    word_count = len(visible.split())

    # Long real articles that happen to have a navbar "Sign in" button are NOT walls.
    if word_count >= 220:
        return False

    html_lower = html.lower()
    has_password_input = 'type="password"' in html_lower or "type='password'" in html_lower
    if has_password_input and word_count < 220:
        return True

    if word_count < 200 and _LOGIN_PHRASE_RE.search(visible):
        return True

    return False


def _reply_count_mismatch(html: str, visible: str) -> bool:
    """Return True if page claims N replies while static HTML contains fewer reply nodes."""
    match = _REPLY_COUNT_RE.search(visible)
    if not match:
        return False
    claimed = int(match.group(1))
    if claimed < 2:
        return False
    soup = BeautifulSoup(html, "lxml")
    found = 0
    for el in soup.find_all(["div", "article", "li", "section"]):
        if el.has_attr("data-reply") or el.has_attr("data-comment-id"):
            found += 1
            continue
        cls = " ".join(el.get("class") or [])
        el_id = el.get("id") or ""
        if _REPLY_NODE_RE.search(cls) or _REPLY_NODE_RE.search(el_id):
            found += 1
    return found < claimed


def _needs_browser(doc: FetchedDoc, account: AccountCreds | None) -> bool:
    """Decide whether to escalate from httpx fast path to Playwright."""
    if doc.status in (0, 404, 410) or doc.status >= 500:
        return False

    if _is_pdf(doc.url, doc.content_type, doc.body_bytes):
        return False
    if _is_binary_non_pdf(doc.content_type, doc.body_bytes):
        return False
    if _is_json(doc.content_type) or _is_plain_text(doc.content_type):
        return False

    # Only HTML responses are eligible for browser rendering.
    if doc.content_type and "html" not in doc.content_type:
        return False

    if doc.is_login_wall or doc.status in (401, 403):
        return _has_form_login(account)

    html = doc.html or ""
    if not html.strip():
        return True

    visible = _extract_visible_text(html)
    has_script = "<script" in html.lower()

    if has_script and len(visible) < 300 and _SPA_ROOT_RE.search(html):
        return True

    if has_script and len(visible) < 120:
        return True

    if has_script and _DEFERRED_MARKER_RE.search(html):
        return True

    if has_script and _reply_count_mismatch(html, visible):
        return True

    return False


def _extract_meta_refresh(html: str, base_url: str) -> str | None:
    """Detect simple <meta http-equiv='refresh' content='0;url=...'> redirects."""
    match = _META_REFRESH_RE.search(html[:4096])
    if not match:
        return None
    raw_target = match.group(1).strip().strip("'\"")
    if not raw_target:
        return None
    next_url = urljoin(base_url, raw_target)
    return next_url if _is_http_url(next_url) else None


def _parse_retry_after_s(header_val: str | None) -> float:
    if not header_val:
        return 0.15
    try:
        secs = float(header_val.strip())
    except ValueError:
        return 0.15
    return max(0.05, min(0.5, secs))


def _stream_get_with_retry(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    deadline: float,
    single_timeout_s: float,
    max_bytes: int,
) -> tuple[int, httpx.Headers, bytes, bool]:
    """Stream GET capped at ``max_bytes`` with 1 retry on transient statuses/resets."""
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        req_timeout = max(0.8, min(single_timeout_s, remaining))
        try:
            with client.stream("GET", url, headers=headers, timeout=httpx.Timeout(req_timeout)) as resp:
                status = resp.status_code
                resp_headers = resp.headers
                if status in TRANSIENT_STATUSES and attempt == 0 and (deadline - time.monotonic()) >= 2.0:
                    time.sleep(_parse_retry_after_s(resp_headers.get("retry-after")))
                    continue
                if status in (301, 302, 303, 307, 308):
                    return status, resp_headers, b"", False

                chunks: list[bytes] = []
                total = 0
                truncated = False
                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    remaining_cap = max_bytes - total
                    if len(chunk) > remaining_cap:
                        chunks.append(chunk[:remaining_cap])
                        total += remaining_cap
                        truncated = True
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                    if time.monotonic() >= deadline:
                        truncated = True
                        break
                return status, resp_headers, b"".join(chunks), truncated
        except (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError):
            if attempt == 0 and (deadline - time.monotonic()) >= 2.0:
                time.sleep(0.15)
                continue
            raise
    raise RuntimeError("unreachable")


def _fetch_httpx(
    url: str,
    account: AccountCreds | None,
    timeout_s: float,
) -> FetchedDoc:
    """Pooled streaming HTTP fetch with loop-safe redirects & cross-origin cookie strip."""
    target_host = _host_of(url)
    current_url = url
    visited: set[str] = set()
    deadline = time.monotonic() + max(1.0, timeout_s)
    warnings: list[WarningItem] = []
    same_origin_cookies: dict[str, str] = (
        _parse_cookie_header(account.cookie) if (account and account.cookie) else {}
    )

    client = _get_http_client()
    for _ in range(MAX_REDIRECTS + 1):
        if current_url in visited:
            return FetchedDoc(
                url=current_url,
                status=0,
                content_type="",
                body_bytes=b"",
                html="",
                warnings=[WarningItem("other", "Circular redirect loop detected.")],
            )
        visited.add(current_url)

        req_headers: dict[str, str] = {}
        # Scope account & chained cookies strictly to the original requested hostname.
        if same_origin_cookies and _host_of(current_url) == target_host:
            req_headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in same_origin_cookies.items())

        try:
            status, resp_headers, body, truncated = _stream_get_with_retry(
                client, current_url, req_headers, deadline, timeout_s, MAX_BODY_BYTES
            )
        except httpx.TimeoutException:
            return FetchedDoc(
                url=current_url,
                status=0,
                content_type="",
                body_bytes=b"",
                html="",
                warnings=[WarningItem("partial", f"HTTP request timed out after {timeout_s:.1f}s.")],
            )
        except httpx.HTTPError as exc:
            msg = _scrub(f"HTTP fetch failed: {type(exc).__name__}", account)
            return FetchedDoc(
                url=current_url,
                status=0,
                content_type="",
                body_bytes=b"",
                html="",
                warnings=[WarningItem("other", msg)],
            )

        # Chain Set-Cookie only when staying on the target host.
        if _host_of(current_url) == target_host:
            set_cookies = resp_headers.get_list("set-cookie")
            if set_cookies:
                same_origin_cookies = _merge_cookie_headers(same_origin_cookies, set_cookies)

        if status in (301, 302, 303, 307, 308):
            location = resp_headers.get("location")
            if not location:
                break
            next_url = urljoin(current_url, location)
            if not _is_http_url(next_url):
                warnings.append(WarningItem("other", "Blocked redirect to unsupported URL scheme."))
                return FetchedDoc(
                    url=current_url,
                    status=status,
                    content_type="",
                    body_bytes=b"",
                    html="",
                    warnings=warnings,
                )
            current_url = next_url
            continue

        if truncated:
            warnings.append(WarningItem("partial", "Response stream truncated at safety/time cap."))

        raw_ctype = resp_headers.get("content-type")
        ctype = _clean_content_type(raw_ctype)

        if _is_pdf(current_url, ctype, body):
            if status in (404, 410):
                warnings.append(WarningItem("not_found", f"Upstream returned HTTP {status}."))
            return FetchedDoc(
                url=current_url,
                status=status,
                content_type=ctype or "application/pdf",
                body_bytes=body,
                html="",
                used_browser=False,
                warnings=warnings,
            )

        if _is_binary_non_pdf(ctype, body):
            warnings.append(WarningItem("other", f"Skipped unsupported binary content ({ctype or 'binary'})."))
            return FetchedDoc(
                url=current_url,
                status=status,
                content_type=ctype or "application/octet-stream",
                body_bytes=body[:1024],
                html="",
                used_browser=False,
                warnings=warnings,
            )

        text = _decode_body(body, raw_ctype)

        # Follow simple HTML <meta http-equiv="refresh"> redirects manually too.
        if status == 200 and ("html" in ctype or not ctype) and len(text) < 4096:
            meta_target = _extract_meta_refresh(text, current_url)
            if meta_target and meta_target != current_url:
                current_url = meta_target
                continue

        xhr_json: list[dict[str, Any]] = []
        if _is_json(ctype) or (_is_plain_text(ctype) and _looks_like_json_body(text)):
            try:
                xhr_json.append({"url": current_url, "data": json.loads(text)})
            except json.JSONDecodeError:
                pass

        is_wall = False
        if status in (404, 410):
            warnings.append(WarningItem("not_found", f"Upstream returned HTTP {status}."))
        elif status in (401, 403):
            is_wall = True
            warnings.append(WarningItem("login_required", f"Upstream returned HTTP {status}."))
        elif status >= 500:
            warnings.append(WarningItem("other", f"Upstream returned HTTP {status}."))
        elif "html" in ctype or not ctype:
            if _looks_like_login_wall(status, text):
                is_wall = True
                warnings.append(
                    WarningItem(
                        "login_required",
                        "Page returned HTTP 200 with a sign-in shell or minimal gated content.",
                    )
                )
            elif _looks_like_soft_404(status, text):
                warnings.append(
                    WarningItem(
                        "not_found",
                        "Page returned HTTP 200 but appears to be a Not Found error page.",
                    )
                )

        return FetchedDoc(
            url=current_url,
            status=status,
            content_type=ctype or "text/html",
            body_bytes=body,
            html=text,
            xhr_json=xhr_json,
            used_browser=False,
            is_login_wall=is_wall,
            warnings=warnings,
        )

    return FetchedDoc(
        url=current_url,
        status=0,
        content_type="",
        body_bytes=b"",
        html="",
        warnings=[WarningItem("other", "Too many redirects while fetching upstream page.")],
    )


def _chromium_executable_path() -> str | None:
    env_override = os.environ.get("PLAYWRIGHT_CHROMIUM_PATH")
    if env_override and Path(env_override).exists():
        return env_override
    if LOCAL_CHROMIUM_PATH.exists():
        return str(LOCAL_CHROMIUM_PATH)
    return None


def _attempt_form_login(page: Any, account: AccountCreds, timeout_ms: int) -> None:
    """Fill and submit a standard username/email + password login form."""
    page.goto(account.login_url, wait_until="domcontentloaded", timeout=timeout_ms)
    user_sel = (
        'input[type="email"], input[name*="user" i], input[name*="email" i], '
        'input[name*="login" i], input[type="text"]'
    )
    pass_sel = 'input[type="password"]'
    page.locator(user_sel).first.fill(account.username, timeout=min(4000, timeout_ms))
    page.locator(pass_sel).first.fill(account.password, timeout=min(4000, timeout_ms))
    submit = page.locator(
        'button[type="submit"], input[type="submit"], '
        'button:has-text("Sign in"), button:has-text("Log in")'
    )
    if submit.count() > 0:
        submit.first.click(timeout=min(4000, timeout_ms))
    else:
        page.locator(pass_sel).first.press("Enter")
    page.wait_for_load_state("domcontentloaded", timeout=min(5000, timeout_ms))
    page.wait_for_timeout(300)


def _expand_details_elements(page: Any) -> None:
    """Open collapsed <details> sections so hidden FAQ/thread content is captured."""
    try:
        page.evaluate("() => document.querySelectorAll('details:not([open])').forEach(d => d.open = true)")
    except Exception:
        pass


def _scroll_for_lazy_content(page: Any, deadline: float) -> None:
    """Bounded infinite-scroll pass (stops early if height doesn't grow)."""
    try:
        prev_height = page.evaluate("() => document.body ? document.body.scrollHeight : 0")
    except Exception:
        return
    for _ in range(MAX_SCROLL_PASSES):
        if time.monotonic() >= deadline - 1.2:
            break
        try:
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(350)
            new_height = page.evaluate("() => document.body ? document.body.scrollHeight : 0")
            if new_height <= prev_height:
                break
            prev_height = new_height
        except Exception:
            break


def _fetch_playwright(
    url: str,
    account: AccountCreds | None,
    deadline: float,
) -> FetchedDoc:
    """Render page in headless Chromium, intercept data XHRs, paginate & scroll."""
    from playwright.sync_api import sync_playwright

    target_host = _host_of(url)
    origin = _origin_of(url)
    xhr_json: list[dict[str, Any]] = []
    xhr_seen_keys: set[tuple[str, str]] = set()
    xhr_bytes = 0
    xhr_auth_failed = False
    warnings: list[WarningItem] = []

    remaining_ms = max(2000, int((deadline - time.monotonic()) * 1000))
    launch_kwargs: dict[str, Any] = {"headless": True}
    exec_path = _chromium_executable_path()
    if exec_path:
        launch_kwargs["executable_path"] = exec_path

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            try:
                context = browser.new_context(ignore_https_errors=False)

                # Block heavy non-text assets to speed up SPA escalations (B8).
                def _route_handler(route: Any) -> None:
                    if route.request.resource_type in BLOCKED_RESOURCE_TYPES:
                        route.abort()
                    else:
                        route.continue_()

                context.route("**/*", _route_handler)

                # Scope account cookie strictly to target origin/host.
                if account and account.cookie:
                    cookie_pairs = _parse_cookie_header(account.cookie)
                    if cookie_pairs:
                        context.add_cookies(
                            [
                                {"name": k, "value": v, "url": origin}
                                for k, v in cookie_pairs.items()
                            ]
                        )

                page = context.new_page()

                def _on_response(resp: Any) -> None:
                    nonlocal xhr_bytes, xhr_auth_failed
                    if _host_of(resp.url) != target_host:
                        return
                    if resp.status in (401, 403) and resp.request.resource_type in ("xhr", "fetch"):
                        xhr_auth_failed = True
                        return
                    if _NOISY_XHR_RE.search(resp.url):
                        return
                    if len(xhr_json) >= MAX_XHR_PAYLOADS or xhr_bytes >= MAX_XHR_TOTAL_BYTES:
                        return
                    ctype = _clean_content_type(resp.headers.get("content-type"))
                    if not _is_json(ctype):
                        return
                    try:
                        raw = resp.body()
                    except Exception:
                        return
                    if len(raw) > MAX_XHR_TOTAL_BYTES or xhr_bytes + len(raw) > MAX_XHR_TOTAL_BYTES:
                        return
                    try:
                        parsed = json.loads(raw.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        return
                    payload_hash = hashlib.sha256(raw).hexdigest()
                    dedup_key = (resp.url, payload_hash)
                    if dedup_key in xhr_seen_keys:
                        return
                    xhr_seen_keys.add(dedup_key)
                    xhr_bytes += len(raw)
                    xhr_json.append({"url": resp.url, "data": parsed})

                page.on("response", _on_response)

                if _has_form_login(account) and account is not None:
                    login_timeout = max(2000, min(6000, remaining_ms // 2))
                    if _host_of(account.login_url) == target_host:
                        try:
                            _attempt_form_login(page, account, login_timeout)
                        except Exception as exc:
                            warnings.append(
                                WarningItem(
                                    "login_required",
                                    _scrub(f"Form login attempt failed: {type(exc).__name__}", account),
                                )
                            )

                nav_timeout = max(2000, int((deadline - time.monotonic()) * 1000) - 500)
                resp = page.goto(url, wait_until="domcontentloaded", timeout=nav_timeout)
                status = resp.status if resp else 200
                final_url = page.url

                # Brief wait for initial XHR hydration.
                page.wait_for_timeout(min(600, max(100, int((deadline - time.monotonic()) * 1000) // 4)))

                # Bounded "load more" / pagination clicking.
                for _ in range(MAX_LOAD_MORE_CLICKS):
                    if time.monotonic() >= deadline - 1.2:
                        warnings.append(
                            WarningItem("partial", "Browser fetch reached time budget; returning partial content.")
                        )
                        break
                    clicked = False
                    candidates = page.locator("button, a, [role='button'], a[rel='next']")
                    try:
                        count = min(candidates.count(), 40)
                    except Exception:
                        break
                    for i in range(count):
                        if time.monotonic() >= deadline - 1.2:
                            break
                        el = candidates.nth(i)
                        try:
                            if not el.is_visible():
                                continue
                            rel = (el.get_attribute("rel") or "").lower()
                            label = (el.inner_text(timeout=400) or "").strip()
                            aria = (el.get_attribute("aria-label") or "").strip()
                            probe = label or aria
                            if probe and _DANGEROUS_BUTTON_RE.search(probe):
                                continue
                            if rel == "next" or (probe and _LOAD_MORE_BUTTON_RE.match(probe)):
                                el.click(timeout=1500)
                                page.wait_for_timeout(450)
                                clicked = True
                                break
                        except Exception:
                            continue
                    if not clicked:
                        break

                _scroll_for_lazy_content(page, deadline)
                _expand_details_elements(page)

                html = page.content()

                # Capture meaningful same-origin iframe content (embedded comment/doc widgets).
                iframe_sections: list[str] = []
                for frame in page.frames[1:]:
                    if not frame.url or _host_of(frame.url) != target_host:
                        continue
                    try:
                        f_html = frame.content()
                        if len(_extract_visible_text(f_html)) >= 40:
                            iframe_sections.append(
                                f'<section data-iframe-src="{frame.url}">{f_html}</section>'
                            )
                    except Exception:
                        continue
                if iframe_sections:
                    extra = "\n".join(iframe_sections)
                    if "</body>" in html.lower():
                        idx = html.lower().rfind("</body>")
                        html = html[:idx] + extra + html[idx:]
                    else:
                        html = html + "\n" + extra

                body = html.encode("utf-8", errors="replace")
                is_wall = _looks_like_login_wall(status, html) or (
                    xhr_auth_failed and len(_extract_visible_text(html).split()) < 100
                )
                if is_wall and not any(w.code == "login_required" for w in warnings):
                    warnings.append(
                        WarningItem(
                            "login_required",
                            "Page still requires login after browser rendering.",
                        )
                    )
                elif _looks_like_soft_404(status, html):
                    warnings.append(
                        WarningItem(
                            "not_found",
                            "Page returned HTTP 200 but appears to be a Not Found error page.",
                        )
                    )

                return FetchedDoc(
                    url=final_url,
                    status=status,
                    content_type="text/html",
                    body_bytes=body,
                    html=html,
                    xhr_json=xhr_json,
                    used_browser=True,
                    is_login_wall=is_wall,
                    warnings=warnings,
                )
            finally:
                browser.close()
    except Exception as exc:
        msg = _scrub(f"Browser render failed: {type(exc).__name__}", account)
        return FetchedDoc(
            url=url,
            status=0,
            content_type="text/html",
            body_bytes=b"",
            html="",
            xhr_json=xhr_json,
            used_browser=True,
            warnings=warnings + [WarningItem("partial", msg)],
        )


def fetch_document(
    url: str,
    account: AccountCreds | None = None,
    timeout_s: float = 16.0,
) -> FetchedDoc:
    """Fetch a URL using pooled httpx first, escalating to Playwright only when needed."""
    if not _is_http_url(url):
        return FetchedDoc(
            url=url,
            status=0,
            content_type="",
            body_bytes=b"",
            html="",
            warnings=[WarningItem("other", "Unsupported URL scheme; only http/https allowed.")],
        )

    budget = max(2.0, float(timeout_s))
    deadline = time.monotonic() + budget
    http_timeout = max(1.0, min(6.0, budget * 0.45))

    doc = _fetch_httpx(url, account=account, timeout_s=http_timeout)

    if _needs_browser(doc, account) and (deadline - time.monotonic()) >= 2.5:
        browser_doc = _fetch_playwright(url, account=account, deadline=deadline)
        # Keep the browser result when it succeeded or recovered more content/XHRs.
        if browser_doc.status > 0 or browser_doc.xhr_json or len(browser_doc.html) > len(doc.html):
            return browser_doc
        doc.warnings.extend(browser_doc.warnings)

    return doc
