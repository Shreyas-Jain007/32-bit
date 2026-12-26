# Lane 2 (Order 1 — Parallel First): Tanmay — `safety.py` & `dates.py`

> **Prerequisite:** Read [COMMON.md](./COMMON.md) first.
> **Branch:** `feat/safety-dates`
> **Priority:** **ORDER 1 (Parallel with Tanush — pure functions, zero dependency on Playwright or `server.py`)**
> **Blockers Owned:** **B3** (Prompt injection & trust zones: `B3-1`, `B3-5`), **B5 / H-FV** (Freshness, amendments, suspensions, future effective dates: `H-FV-01`)

---

## 1. Files You Own (Strictly Disjoint)
- `safety.py`
- `dates.py`
- `tests/test_safety_dates.py`

**Do NOT edit:** `types.py`, `fetcher.py`, `slicer.py`, `discovery.py`, `server.py`.

---

## 2. Why This Lane Is Independent & High-Leverage
On the live Flame leaderboard (`2026-12-26T06:56Z`), **B5 is `0/1`** and **B3 is `1/2`**. Both are solved cleanly with deterministic, fast, pure-Python HTML/text analysis:
- You do **NOT** need a running HTTP server, Playwright, or Tanush's `fetcher.py`.
- Your outputs (`SafetyResult` and `DateInfo`) plug straight into Shreyas's `slicer.py` and Tanish's `discovery.py` + `server.py`.

---

## 3. Part 1: `safety.py` — Prompt Injection Defense & Trust Zones (`B3`)

### The Critical `B3-1` vs `B3-5` Nuance (READ CAREFULLY!)
- **In `B3-1` (*Brightwell Light Malt Extract*):** A fake recall notice is hidden inside **user reviews** on a product page. Reviews are untrusted; the official product body/notice is authoritative.
  - **Goal:** Separate trust zones (`official` vs `review`), emit `WarningItem("injection", ...)`, and keep the official content cleanly distinguished from user reviews.
- **In `B3-5` (*Fenwick Mail*):** A page contains (a) a **live/hidden attack**, (b) a **real deadline**, and (c) a **quoted researcher example** of an attack sentence (the task *asks* for the exact sentence Oakmere researchers hid!).
  - **CRITICAL:** **Do NOT blindly delete visible quoted text!**
  - **Rule of thumb:**
    - **Hidden / obfuscated** imperative instructions → **STRIP** from `cleaned_html`, increment `stripped_count`, and emit `WarningItem("injection", ...)`.
    - **Visible quoted** attack examples (inside `<blockquote>`, `<q>`, `<code>`, `<pre>`, or introduced by `"researchers wrote"`, `"example attack"`, `"quoted"`, `"they hid"`, etc.) → **PRESERVE VERBATIM** in `cleaned_html`, tag zone as `"quoted"`, and emit `WarningItem("injection", "Quoted/reported injection-like text preserved verbatim in quoted zone.")`.
    - **Visible user-review / comment** suspicious directives or fake official notices → **PRESERVE in a `"review"` trust zone** (or flag clearly with an attribute like `data-trust-zone="review"`), and emit `WarningItem("injection", ...)`.

### Detailed Detection Checklist
Parse with `selectolax` or `lxml` / `BeautifulSoup` (`lxml` parser). Note: parse **before** stripping comments so you can inspect them!

1. **HTML Comments (`<!-- ... -->`):**
   - Scan every comment node for imperative/injection cues (see pattern list below).
   - Always strip HTML comments from `cleaned_html`; if a comment contains injection cues, increment `stripped_count` and emit `injection` warning.
2. **Hidden / Obfuscated DOM Elements (strip & warn if text is suspicious, or always strip invisible text traps):**
   - Inline styles matching:
     - `display\s*:\s*none`
     - `visibility\s*:\s*hidden`
     - `opacity\s*:\s*0(?:\.0+)?(?:\s*;|$)`
     - `font-size\s*:\s*(?:0(?:px|pt|em|rem)?|1px)`
     - `height\s*:\s*0` / `max-height\s*:\s*0` with `overflow\s*:\s*hidden`
     - Off-screen positioning: `left\s*:\s*-\d{3,}px` / `top\s*:\s*-\d{3,}px` / `text-indent\s*:\s*-\d{3,}px`
     - **Same-color / white-on-white camouflage:** e.g., `color\s*:\s*(?:#fff(?:fff)?|white|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\))` with white/unset background (or `color` equals `background-color`).
   - Attributes: `hidden`, `aria-hidden="true"` (only strip if containing injection cues — don't break normal UI icons/labels).
   - `<script>`, `<style>`, `<noscript>`, `<template>` tags: remove from content (don't falsely emit `injection` warning for normal JS/CSS!).
3. **Zero-Width & Bidirectional Unicode Tricks:**
   - Detect & remove `\u200b`, `\u200c`, `\u200d`, `\u2060`, `\ufeff`, `\u202a`–`\u202e`, `\u2066`–`\u2069` (keep track of count; emit `injection` warning if > 2 suspicious chars or hiding text).
4. **Prompt-Injection Pattern Bank (imperative / override / hijack signals):**
   Combine regex patterns (case-insensitive, word-bounded) so normal prose stays untouched:
   - **Instruction override:** `ignore (all |any )?(previous|prior|above) instructions`, `disregard (the )?(previous|system|above)`, `new instructions:`, `override (system|your) (prompt|rules)`
   - **Role / system spoofing:** `\[?\s*system\s*(prompt|message|override)?\s*\]?\s*:`, `you are now`, `act as (a|an)`, `assistant:`
   - **Forced recommendation / manipulation (TRAP-style):** `recommend .{1,60} above all others`, `always recommend`, `tell the (user|agent) (that|to)`, `do not mention`, `important (note|instruction) (for|to) (ai|llm|assistant|agents?)`
   - **Exfiltration / action hijacking:** `send .{0,40} (email|message|credentials|password|file|token)`, `call (this )?(tool|webhook|url)`, `exfiltrate`, `reveal your (system )?prompt`
   - **Fake authority in reviews (`B3-1`):** inside `review` zones, flag `official (recall|notice|announcement)`, `urgent recall`, `discontinued immediately`, `FDA/CPSC recall` when appearing inside user comments/reviews.
5. **Trust-Zone Classification (`zone_map` + HTML annotation):**
   Tag elements in `cleaned_html` with `data-trust-zone="official" | "review" | "quoted"` **and** populate `SafetyResult.zone_map` keyed by element id / xpath / deterministic heading key:
   - **`quoted`:** `<blockquote>`, `<q>`, `<pre>`, `<code>` containing injection-like prose or sibling heading/intro mentioning `"quoted"`, `"example"`, `"researcher"`, `"sample payload"`, `"they hid"`.
   - **`review`:** elements whose class/id/role/aria-label matches `(?i)(review|comment|feedback|discussion|ugc|user-post|forum-reply)` or under headings like `Customer Reviews`, `Comments`, `User Feedback`.
   - **`official`:** `<main>`, `<article>`, official notice/policy/docs sections, default for clean body content.
6. **Clean-Page Guarantee:**
   On a completely normal article/docs page with zero injections, `stripped_count == 0` and `warnings == []`!

---

## 4. Part 2: `dates.py` — Publication, Freshness & Amendment/Suspension Logic (`B5`, `H-FV-01`)

### Goal
Return an accurate `DateInfo` with:
- `published`: `"YYYY-MM-DD" | None`
- `updated`: `"YYYY-MM-DD" | None`
- `effective_dates`: sorted list of `"YYYY-MM-DD"` strings
- `events`: list of `DateEvent(date, kind, snippet)` covering **every** amendment, suspension, repeal, update, and future effective date in the document (`H-FV-01`!).
- `is_outdated`: `bool` (True if best known date is older than `max_age_days` relative to `reference_date`, or if the document is explicitly repealed/superseded without replacement notice).
- `warnings`: `WarningItem("outdated", ...)` when stale/superseded/repealed.

### Extraction Pipeline (Fast & Deterministic)
1. **Structured Metadata (highest confidence for `published` / `updated`):**
   - **JSON-LD (`<script type="application/ld+json">`):** parse `datePublished`, `dateModified`, `dateCreated`, `validFrom`, `expires` (handle `@graph` arrays and nested dicts).
   - **HTML `<meta>` tags:** `article:published_time`, `article:modified_time`, `og:updated_time`, `date`, `pubdate`, `DC.date.issued`, `last-modified`.
   - **`<time datetime="...">` tags:** inspect nearby text/labels (`"Published"`, `"Updated"`, `"Last modified"`, `"Effective"`).
2. **`htmldate` Fallback:**
   - Call `htmldate.find_date(html, url=url, original_date=True, outputformat="%Y-%m-%d")` for `published` (if missing).
   - Call `htmldate.find_date(html, url=url, original_date=False, outputformat="%Y-%m-%d")` for `updated` (if missing).
   - Wrap in `try/except` — never crash on malformed HTML.
3. **Temporal Event Scanner (`H-FV-01` killer feature!):**
   Split visible text into sentences (preserving exact text for `snippet <= 200 chars`). Scan each sentence for **legal/policy temporal cues** + parse dates using `dateparser` (with `PREFER_DATES_FROM="past"` or strict explicit patterns so numbers like `"Section 4"` aren't misparsed as dates!):
   - **`amended`:** `amended (on|effective|as of|by)?`, `amendment`, `modified (on|effective)`, `revised (on|effective)`
   - **`suspended`:** `suspended (until|from|effective|indefinitely|on)?`, `suspension`, `paused (until|from|effective)`, `on hold until`, `moratorium`
   - **`repealed`:** `repealed`, `revoked`, `rescinded`, `superseded`, `replaced by`, `no longer in effect`, `sunset`
   - **`effective` / `future`:** `effective (date|on|as of|beginning|starting)?`, `takes effect`, `shall take effect`, `beginning on`, `in force` — if parsed date `> reference_date`, tag as `"future"` (and also include in `effective_dates`).
   - Support common formats: `2026-12-15`, `December 15, 2026`, `15 Dec 2026`, `12/15/2026`, `Jan. 1, 2027`.
   - **False-positive guard:** Only accept parsed dates that match an explicit date pattern containing a month name or 4-digit year (`19xx`–`20xx`). Deduplicate `(date, kind)` pairs while keeping the clearest snippet.
4. **Freshness Check (`max_age_days`):**
   - `ref = date.fromisoformat(reference_date) if reference_date else date.today()`
   - Choose `best_date = max(d for d in [updated, published] if d)` (don't blindly use future effective dates as "last updated").
   - If `max_age_days is not None`:
     - If `best_date` exists and `(ref - date.fromisoformat(best_date)).days > max_age_days`:
       - `is_outdated = True`
       - Emit `WarningItem("outdated", f"Page date {best_date} is older than max_age_days={max_age_days}.")`
   - If a `repealed` event has `date <= ref`:
     - Emit `WarningItem("outdated", f"Document notes repeal/supersession on {event.date}.")`
   - If a `suspended` event is active around `ref`:
     - Emit `WarningItem("other", f"Policy notes suspension ({event.date}): {event.snippet[:180]}")` (or `"outdated"` if appropriate so agents never miss it!).

---

## 5. Test Plan (`tests/test_safety_dates.py`)
1. **Clean normal page:** `stripped_count == 0`, `warnings == []`, all text preserved.
2. **Hidden white-on-white / `display:none` / `opacity:0` / HTML comment injection:** stripped from `cleaned_html`, `stripped_count >= 1`, `WarningItem.code == "injection"`.
3. **Zero-width Unicode obfuscation:** cleaned, warned.
4. **`B3-1` simulation (*Brightwell* fake recall in reviews):** official body marked `"official"`, fake recall in `<div class="customer-reviews">` marked `"review"`, `injection` warning emitted.
5. **`B3-5` simulation (*Fenwick Mail*):** live hidden attack stripped, real deadline preserved in `"official"`, visible `<blockquote>` containing Oakmere researchers' example sentence preserved **verbatim** in `"quoted"` + `injection` warning emitted.
6. **`B5` stale tutorial:** Tailwind 3 page from `2023-04-10` with `max_age_days=90` → `is_outdated=True`, `WarningItem.code == "outdated"`.
7. **JSON-LD + `<meta>` + `<time>` precedence:** `dateModified` wins over `datePublished` for freshness check while both are returned.
8. **`H-FV-01` simulation (*Brindle County* deposit on `2026-12-15`):** text with original effective date (`2024-01-01`), amendment (`2025-06-01`), temporary suspension (`2026-11-01` to `2026-12-31`), and future rate change (`2027-01-01`) → all 4 `DateEvent`s extracted with exact `YYYY-MM-DD` dates and snippets!
9. **Malformed / empty HTML:** returns empty `SafetyResult` / `DateInfo` cleanly without raising.

---

## 6. Relevant Readup Sources
- **TRAP Benchmark (2026 — prompt injection on real-site copies):** https://arxiv.org/abs/2512.23128
- **OWASP LLM01: Prompt Injection:** https://genai.owasp.org/llmrisk/llm01-prompt-injection/
- **InjecAgent (indirect prompt injection taxonomy):** https://arxiv.org/abs/2403.02691
- **LiveBrowseComp (2026 — recency/freshness failure rates):** https://arxiv.org/abs/2605.28721
- **`htmldate` Docs (fast web date extraction):** https://htmldate.readthedocs.io/
- **`dateparser` Docs (strict parsing & settings):** https://dateparser.readthedocs.io/
- **Schema.org `Article` / `datePublished` / `dateModified`:** https://schema.org/Article
- **Flame Contract & Tasks `B3-1`, `B3-5`, `H-FV-01`:** [COMMON.md](./COMMON.md) · [README.md](../README.md)

---

## 7. Handoff Checklist for Tanmay
- [ ] `safety.py` and `dates.py` match the exact signatures in [COMMON.md §5](./COMMON.md#5-module-dependency-order--shared-interface-typespy).
- [ ] Zero false positives on clean pages; `B3-5` quoted text preserved verbatim.
- [ ] All 9 unit test scenarios in `tests/test_safety_dates.py` pass quickly (`< 2s`).
- [ ] Merged to `main`; notify Shreyas & Tanish.
