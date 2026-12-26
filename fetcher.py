"""Fast HTTP fetcher with selective Playwright escalation (Lane 1 — Tanush).

Key guarantees:
- Static HTML, PDFs, JSON, and plain text take the httpx fast path (no browser).
- Follows redirects manually so account cookies are strictly stripped on
  cross-origin hops.
- Escalates to Playwright only for SPA/thin shells, JS pagination/load-more,
  XHR-backed threads (e.g. B4-1), or interactive login forms.
- Detects fake HTTP 200 login walls without false positives on normal articles.
- Scrubs account credentials/cookies from all logs and warning details.
"""

from __future__ import annotations

import json
import os
import re
import time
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
MAX_LOAD_MORE_CLICKS = 5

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
    r"show more replies|"
    r"show all replies|"
    r"view all \d+ replies|"
    r"data-fetch-url|"
    r"\bhx-get=|"
    r"enable javascript|"
    r"javascript is required"
    r")"
)

_LOAD_MORE_BUTTON_RE = re.compile(
    r"(?i)^(load more|show more|more replies|load more replies|show more replies|"
    r"show all replies|view all \d+ replies|load next|next page)$"
)

_REPLY_COUNT_RE = re.compile(r"(?i)\b(\d{1,4})\s+replies\b")
_REPLY_NODE_RE = re.compile(r"(?i)\b(?:reply|comment|post-body|message-item)\b")


def _clean_content_type(raw: str | None) -> str:
    if not raw:
        return ""
    return raw.split(";", 1)[0].strip().lower()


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


def _fetch_httpx(
    url: str,
    account: AccountCreds | None,
    timeout_s: float,
) -> FetchedDoc:
    """Fast HTTP fetch with manual redirect handling to prevent cookie leaks."""
    target_host = _host_of(url)
    current_url = url
    warnings: list[WarningItem] = []

    with httpx.Client(
        headers=DEFAULT_HEADERS,
        timeout=httpx.Timeout(timeout_s),
        follow_redirects=False,
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            req_headers: dict[str, str] = {}
            # Scope account.cookie strictly to the original requested hostname.
            if account and account.cookie and _host_of(current_url) == target_host:
                req_headers["Cookie"] = account.cookie

            try:
                resp = client.get(current_url, headers=req_headers)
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

            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if not location:
                    break
                next_url = urljoin(current_url, location)
                if not _is_http_url(next_url):
                    break
                current_url = next_url
                continue

            body = resp.content
            if len(body) > MAX_BODY_BYTES:
                body = body[:MAX_BODY_BYTES]
                warnings.append(WarningItem("partial", "Response body truncated at 10 MiB safety cap."))

            ctype = _clean_content_type(resp.headers.get("content-type"))
            status = resp.status_code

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

            encoding = resp.encoding or "utf-8"
            try:
                text = body.decode(encoding, errors="replace")
            except LookupError:
                text = body.decode("utf-8", errors="replace")

            xhr_json: list[dict[str, Any]] = []
            if _is_json(ctype):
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
    submit = page.locator('button[type="submit"], input[type="submit"], button:has-text("Sign in"), button:has-text("Log in")')
    if submit.count() > 0:
        submit.first.click(timeout=min(4000, timeout_ms))
    else:
        page.locator(pass_sel).first.press("Enter")
    page.wait_for_load_state("domcontentloaded", timeout=min(5000, timeout_ms))


def _fetch_playwright(
    url: str,
    account: AccountCreds | None,
    deadline: float,
) -> FetchedDoc:
    """Render page in headless Chromium, intercept same-origin XHR JSON, and click load-more."""
    from playwright.sync_api import sync_playwright

    target_host = _host_of(url)
    origin = _origin_of(url)
    xhr_json: list[dict[str, Any]] = []
    xhr_bytes = 0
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
                    nonlocal xhr_bytes
                    if len(xhr_json) >= MAX_XHR_PAYLOADS or xhr_bytes >= MAX_XHR_TOTAL_BYTES:
                        return
                    if _host_of(resp.url) != target_host:
                        return
                    ctype = _clean_content_type(resp.headers.get("content-type"))
                    if not _is_json(ctype):
                        return
                    try:
                        raw = resp.body()
                    except Exception:
                        return
                    if len(raw) > MAX_XHR_TOTAL_BYTES:
                        return
                    if xhr_bytes + len(raw) > MAX_XHR_TOTAL_BYTES:
                        return
                    try:
                        parsed = json.loads(raw.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        return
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
                    candidates = page.locator("button, a, [role='button']")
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
                            label = (el.inner_text(timeout=400) or "").strip()
                            if label and _LOAD_MORE_BUTTON_RE.match(label):
                                el.click(timeout=1500)
                                page.wait_for_timeout(450)
                                clicked = True
                                break
                        except Exception:
                            continue
                    if not clicked:
                        break

                html = page.content()
                body = html.encode("utf-8", errors="replace")
                is_wall = _looks_like_login_wall(status, html)
                if is_wall and not any(w.code == "login_required" for w in warnings):
                    warnings.append(
                        WarningItem(
                            "login_required",
                            "Page still requires login after browser rendering.",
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
    """Fetch a URL using httpx first, escalating to Playwright only when needed."""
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
