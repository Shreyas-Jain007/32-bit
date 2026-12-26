# Lane 1 (Order 1 — First): Tanush — `types.py` & `fetcher.py`

> **Prerequisite:** Read [COMMON.md](./COMMON.md) first.
> **Branch:** `feat/fetcher`
> **Priority:** **ORDER 1 (Do First — unblocks Shreyas's integration and Tanish's E2E server)**
> **Blockers Owned:** **B4** (Locked / empty 200 OK pages), **B8** (Fast HTTP vs full browser)

---

## 1. Files You Own (Strictly Disjoint)
- `types.py` *(commit this + empty stubs for the other 4 modules to `main` FIRST before branching!)*
- `fetcher.py`
- `tests/test_fetcher.py`

**Do NOT edit:** `safety.py`, `dates.py`, `slicer.py`, `discovery.py`, `server.py`.

---

## 2. Why This Lane Goes First
Every downstream module depends on two things from you:
1. **`types.py`** — the frozen dataclasses shared across all 4 people's agents.
2. **`FetchedDoc`** — clean raw HTML/bytes + intercepted XHR JSON + accurate `is_login_wall` / `warnings` metadata, delivered fast (HTTPX by default) and completely (Playwright only when needed).

Without reliable `fetcher.py`:
- `B4-1` (*Tidepool forum*, 14 replies behind HTTP 200 + JS/pagination) comes back empty.
- `B8` blows the `20s` per-call budget if every static page launches Chromium.
- Authenticated pages leak credentials or silently return `"Sign in to continue"`.

---

## 3. Detailed Engineering Requirements

### A. Commit `types.py` + Empty Stubs First
Copy the exact dataclasses and function signatures from [COMMON.md §5](./COMMON.md#5-module-dependency-order--shared-interface-typespy) into `types.py`, and commit minimal `NotImplementedError` stubs for `safety.py`, `dates.py`, `slicer.py`, and `discovery.py` so Tanmay, Shreyas, and Tanish can branch immediately without import errors.

### B. `httpx` Fast Path (Default — `< 0.5s` for Static Pages)
- Use `httpx.Client` (or async client wrapped cleanly for sync `fetch_document`, keeping one thread-safe client pool or clean lifecycle) with:
  - `follow_redirects=True` **internally** (with `max_redirects=5`) — our *engine's* own HTTP response never returns 3xx.
  - Sensible timeout derived from `timeout_s` (default `16.0s`, leave `>= 6s` headroom if Playwright escalation might trigger!).
    - Recommended budget split: **fast HTTP attempt cap `min(6.0, timeout_s * 0.45)`**, Playwright cap = remaining budget minus `1.0s` safety margin.
  - Realistic standard `Accept` / `Accept-Language` headers (do **NOT** spoof fingerprints or evade anti-bot challenges).
  - **Content-Type sniffing:**
    - If `application/pdf` or URL ends in `.pdf` or body starts with `%PDF-`: return `FetchedDoc` with `body_bytes`, `html=""`, `used_browser=False`. Never try to open PDFs in Playwright!
    - If `application/json` or `+json`: decode into `html` (or store parsed list/dict in `xhr_json` too) and return immediately (`used_browser=False`).
    - If `text/plain` / `text/markdown`: return immediately (`used_browser=False`).
- **Scoped `account` handling on fast path:**
  - Parse `urlsplit(url).netloc.lower()`. Apply `account.cookie` header **ONLY** to that exact host (never forward on cross-origin redirects!).
  - If an internal redirect jumps to a different host, strip the `Cookie` header via an event hook / redirect check.
  - Never log `account.password`, `account.cookie`, or raw `Set-Cookie` headers.
- **HTTP status handling:**
  - `404` / `410` → `WarningItem("not_found", f"Upstream returned HTTP {status}")`
  - `401` / `403` → `is_login_wall=True`, `WarningItem("login_required", f"Upstream returned HTTP {status}")` (do NOT hang in Playwright on hard 401/403 unless `account.login_url` is provided).
  - `5xx` / timeout → `WarningItem("other", ...)` or `"partial"` if partial bytes received.

### C. Login-Wall & Empty-SPA-Shell Heuristics (`is_login_wall` & Escalation Trigger)
Write two crisp, well-tested helper functions:

1. **`_looks_like_login_wall(status: int, html: str) -> bool`**
   - True if `status in (401, 403)`.
   - True if visible text is short (`< 1,500` chars) AND matches strong login signals:
     - `<input type="password"` present AND no substantial `<article>`/`<main>` content, OR
     - phrases like `"sign in to continue"`, `"log in to view"`, `"please sign in"`, `"authentication required"`, `"members only"` combined with low word count (`< 200` words).
   - **False-positive guard:** A normal 2,000-word article that happens to have a `"Sign in"` link in its navbar is **NOT** a login wall! Always check visible word count / main content length.

2. **`_needs_browser(doc: FetchedDoc) -> bool`**
   Escalate to Playwright **only** when at least one is true:
   - `content_type` is HTML (not PDF, JSON, plain text) AND:
     - Visible body text (after stripping `<script>`, `<style>`, `<noscript>`) is very thin (`< 300` chars) AND page has `<script>` tags or SPA root markers (`id="root"`, `id="app"`, `id="__next"`, `data-reactroot`, `ng-app`).
     - Page contains explicit deferred-loading markers (`"loading..."`, `"enable javascript"`, `"data-load-more"`, `"load more replies"`, `"show more replies"`, `hx-get`, `data-fetch-url`).
     - `is_login_wall` is True **and** `account` has `login_url`/`username`/`password` (so we can actually log in via browser if cookie auth wasn't enough).
     - Pagination/comment shell detected: e.g., mentions `"14 replies"` or `data-count="N"` while fewer than `N` comment nodes exist in static HTML.

### D. Playwright Escalation Path (B4-1 + Dynamic Auth)
- **Browser launch (reuse one browser instance lazily across calls for speed!):**
  - Check if `/home/oliver-petrovsky/.cache/ms-playwright/chromium-1260/chrome-linux64/chrome` exists; if so, pass it as `executable_path=...` (this host does not have `chromium_headless_shell-1260`). Otherwise fall back to Playwright's default `launch(headless=True)`.
  - Use a fresh `browser.new_context()` per `(url_host, account_scope)` so cookies/storage **never** leak between benchmark accounts or hosts!
- **XHR / JSON Interception:**
  - Attach `page.on("response", ...)` listener collecting JSON responses from the **same origin** (or `/api/` paths) into `xhr_json: list[dict]`.
  - Cap collected JSON payloads (e.g., max 500 KiB total, max 20 payloads) so a huge feed can't OOM or blow latency.
  - Record both `response.url` and parsed body: `{"url": resp.url, "data": parsed}`.
- **Scoped Auth in Browser:**
  - If `account.cookie`: parse `name=value` pairs and add via `context.add_cookies(...)` scoped strictly to target domain.
  - If `account.login_url` and `account.username` and `account.password`:
    - Visit `account.login_url` (only if same host or explicitly provided), fill username/email & password inputs, submit, wait for navigation (`domcontentloaded`), then navigate to target `url`.
    - Check again after login if `_looks_like_login_wall` is still True → emit `WarningItem("login_required", "Login did not unlock page content.")`.
- **Pagination / Load-More Loop (Bounded):**
  - Use `wait_until="domcontentloaded"` (**NOT** `networkidle` — streaming/telemetry hangs `networkidle`!). Wait briefly (e.g., `0.5s–1.2s`) for initial XHRs.
  - Up to **5 clicks** (respecting remaining `timeout_s`): look for visible buttons/links matching regex `(?i)^(load more|show more|more replies|show all replies|next|view all \d+ replies)` and click them, waiting ~`400ms` after each click for DOM/XHR updates.
  - Also scroll to bottom once if an infinite-scroll marker exists.
- **Warning emission:**
  - If timeout hit mid-pagination → keep what was loaded and emit `WarningItem("partial", "Browser fetch reached time budget; returning partial content.")`.
  - If `is_login_wall` remains True after auth attempt → emit `WarningItem("login_required", "Page requires login or returned an empty sign-in shell.")`.
  - Scrub any exception message before putting it into `WarningItem.detail` (never leak `account` values!).

### E. Lightweight Watch / Change Hook (Optional B8 Bonus)
Store a tiny in-memory `dict[url, sha256_of_visible_text]` (or `ETag`/`Last-Modified` conditional headers on `httpx`). Only add if core B4 + B8 fast/slow routing is already green.

---

## 4. Test Plan (`tests/test_fetcher.py`)
Spin up a local `http.server` / FastAPI mock server on an ephemeral port (`0`):
1. **Static HTML page** → `used_browser=False`, status 200, completes in `< 0.5s` (`B8`).
2. **PDF document** (`application/pdf` with `%PDF-` bytes) → `used_browser=False`, `body_bytes` intact, `html == ""`.
3. **JSON API endpoint** → `used_browser=False`, `xhr_json` populated.
4. **Fake HTTP 200 login wall** (`"Sign in to continue"` + password input, 20 words) → `is_login_wall=True`, `WarningItem.code == "login_required"` (`B4`).
5. **False-positive login test** (500-word article with `"Sign in"` in navbar) → `is_login_wall=False`, `used_browser=False`.
6. **SPA / XHR paginated forum (`B4-1` simulation):** initial HTML has `<div id="replies"></div>` + JS fetching `/api/replies?page=1` and a `"Load more replies"` button loading page 2 (total 14 replies) → `used_browser=True`, all 14 replies present in `html` or `xhr_json`.
7. **Scoped cookie auth:** mock server checks `Cookie: session=ok` and returns 14 replies; without cookie returns login wall. Verify cookie is NOT sent if redirected to a different host.
8. **Hard 404 / 403 / timeout** → clean `FetchedDoc` with `not_found` / `login_required` / `partial`, never unhandled crash, never logs `account.password` or `account.cookie`.

---

## 5. Relevant Readup Sources
- **httpx Docs (redirects, timeouts, event hooks, cookies):** https://www.python-httpx.org/advanced/clients/ · https://www.python-httpx.org/advanced/event-hooks/
- **Playwright Python Docs (network interception, auth contexts, locators):** https://playwright.dev/python/docs/network · https://playwright.dev/python/docs/browser-contexts · https://playwright.dev/python/docs/auth
- **HTTP Semantics (401/403/404 vs fake 200 OK):** https://developer.mozilla.org/en-US/docs/Web/HTTP/Status
- **Playwright Chromium Launch Options (`executable_path`):** https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch
- **Flame Contract & Practice Task `B4-1`:** [COMMON.md](./COMMON.md) · [README.md](../README.md)

---

## 6. Handoff Checklist for Tanush
- [ ] `types.py` + empty module stubs committed to `main` first.
- [ ] `fetcher.py` passes all 8 mock tests in `tests/test_fetcher.py`.
- [ ] Average static HTML lookup is well under `0.5s` (`B8`).
- [ ] Zero credentials/cookies appear in any log or warning string.
- [ ] Merged to `main`; notify Shreyas & Tanish that `fetch_document()` is live.
