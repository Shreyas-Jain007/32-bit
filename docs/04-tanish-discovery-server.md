# Lane 4 (Order 3 — Final Integration, Can Start NOW): Tanish — `discovery.py` & `server.py`

> **Prerequisite:** Read [COMMON.md](./COMMON.md) first.
> **Branch:** `feat/discovery-server`
> **Priority:** **ORDER 3 (Integrates at the end — BUT Phase A is 100% buildable & testable BEFORE Tanush/Tanmay/Shreyas finish!)**
> **Blockers Owned:** **B6** (Empirical benchmarks vs SEO listicles: `B6-1`), **B9** (Role-aware ranking: `B9-1`, `B9-2`), plus E2E contract hardening & live benchmark runs

---

## 1. Files You Own (Strictly Disjoint)
- `discovery.py`
- `server.py`
- `tests/test_discovery_e2e.py`

**Do NOT edit:** `types.py`, `fetcher.py`, `safety.py`, `dates.py`, `slicer.py`.

---

## 2. How You Can Finish Phase A *Before* Tanush Finishes
`discovery.find_results(...)` accepts **dependency-injected `fetch_fn` and `dates_fn`** callables:
```python
def find_results(
    query: str,
    role: str | None = None,
    freshness: dict[str, Any] | None = None,
    source: dict[str, Any] | None = None,
    account: AccountCreds | None = None,
    fetch_fn: Callable[[str, AccountCreds | None, float], FetchedDoc] | None = None,
    dates_fn: Callable[..., DateInfo] | None = None,
) -> list[SearchCandidate]:
```
That means **right now** (even before `fetcher.py` or `dates.py` exist!), you can:
1. Build the entire `discovery.py` (HTML/JSON `source.search_url` parsing, `bm25s` retrieval, **role conditioning**, **trust/benchmark scoring**, **freshness boost**, optional open-web fallback).
2. Pass fake `fetch_fn` and `dates_fn` in `tests/test_discovery_e2e.py` to verify `B6-1`, `B9-1`, `B9-2`, and `B5` ranking with 100% determinism.
3. Wait for Tanush + Tanmay + Shreyas to merge to `main`, then do **Phase B** (wire `server.py`, run E2E + `run-benchmark.sh` smoke check + `MODE=practice`).

---

## 3. Phase A: `discovery.py` — Candidate Discovery & Ranking (`B6`, `B9`, `B5`)

### A. `source.search_url` Handling (Primary Flame Benchmark Mode)
When `source` contains `search_url`:
- **NEVER rewrite, normalize away tokens, or replace `<site>-<token>.sites.hack.produck.dev` URLs.** Always resolve relative links via `urljoin(search_url, href)`.
- Try fetching `search_url` with query params properly appended (preserve any existing query params in `search_url`, set `q=query` — if empty/404, try `query=query` or bare `search_url` once).
- **JSON response support:** handle common shapes:
  - `{"results": [...]}` / `{"items": [...]}` / `{"hits": [...]}` / bare `[...]`
  - Extract `url` (or `link`/`href`), `title`, `snippet`/`summary`/`description`, `date`/`published`/`updated`.
- **HTML response support:**
  - Parse result items (`article`, `li`, `.result`, `.search-result`, `a[href]`) skipping navigation/header/footer/self-anchor/login links.
  - Extract nearby snippet text (paragraph/list-item text) and any visible date string (`<time>`, `YYYY-MM-DD`, `"Dec 2026"`).
- **Deduplicate** by exact URL (keeping the richest snippet/title).
- **Time budget:** keep discovery well inside the `16.0s` soft timeout (e.g., `fetch_fn` timeout `<= 6.0s` for `search_url`; if inspecting top candidates for `dates`/`B6` signals, cap enrichment at top 5–8 candidates or skip if time remaining `< 3s`).

### B. Optional Open-Web Fallback (When `source.search_url` Is Absent)
- **Off by default unless API key env var is set** — never fail or crash when keys aren't present:
  - `BRAVE_API_KEY` → Brave Search API
  - `EXA_API_KEY` → Exa Search API
  - `TAVILY_API_KEY` → Tavily Search API
- If `source` is absent AND no API key is configured, return `[]` cleanly (valid under `agent-search/1`!).

### C. Multi-Signal Reranker (`bm25s` + Role + Trust + Freshness)
Score every candidate into a deterministic composite score, and map final `trust` cleanly to `[0.0, 1.0]`.

#### 1. Base Lexical Relevance (`bm25s`)
- Tokenize `title + snippet + url_path + query`.
- Use `bm25s` when candidate count >= 2 (fast local BM25; fall back gracefully to simple TF overlap for 1 candidate or empty corpus).
- Normalize BM25 score to `[0, 1]`.

#### 2. Role Conditioning (`B9-1`, `B9-2` — Currently `0/2` on Live Leaderboard!)
If `role` is provided, expand role intent into weighted keyword clusters and boost matching title/URL/snippet terms so **the same query from 3 different roles returns 3 different `#1` results!**

Build a clean, generalizable role-keyword map (plus token overlap with `role` itself for unseen hidden roles in `H-*`!):
- **Finance / Billing / Pricing / CFO / Procurement:** `price`, `pricing`, `cost`, `billing`, `plan`, `tier`, `fee`, `usd`, `$`, `per month`, `per million`, `invoice`, `budget`, `quota`, `free tier`, `enterprise`, `overage`, `grant`, `funding`, `rent`, `permit fee`
- **Engineering / Developer / Ops / SRE:** `api`, `cpu`, `memory`, `ram`, `limit`, `limits`, `latency`, `throughput`, `runtime`, `sdk`, `config`, `deployment`, `architecture`, `rate limit`, `timeout`, `bundle`, `specs`, `dimensions`, `power`, `generator`, `water`, `capacity`
- **Security / Compliance / Legal / CISO / Risk:** `security`, `isolation`, `sandbox`, `v8`, `patch`, `sla`, `cve`, `vulnerability`, `compliance`, `soc 2`, `gdpr`, `hipaa`, `encryption`, `audit`, `breach`, `zero trust`, `permission`, `food safety`, `health code`, `liability`, `insurance`, `fire`
- **Disaster Relief / Emergency / Humanitarian:** `emergency`, `disaster`, `relief`, `shelter`, `rapid`, `deployment`, `autonomous`, `solar`, `potable`, `water`, `off-grid`, `logistics`, `fema`, `crisis`
- **Festival / Events / Hospitality:** `festival`, `event`, `outdoor`, `crowd`, `serving`, `menu`, `throughput`, `vendor`, `catering`, `permit`, `health inspection`, `power hookup`, `open-air`
- **Community / Education / Cooking Course / Workshop:** `community`, `course`, `class`, `training`, `teaching`, `curriculum`, `workshop`, `kitchen stations`, `participants`, `nonprofit`, `beginner`, `lesson`
- **Always add raw tokens from `role`** so hidden final roles (`H-*`) automatically work even if not in the preset dictionary!
- **Scoring effect:** strong bonus (e.g., `+0.35` to `+0.50`) when title/URL/snippet strongly matches the role's intent terms; mild penalty if candidate clearly targets a *different* role's focus.

#### 3. Trust Score & Anti-SEO-Spam (`B6-1` — Currently `0/1` on Live Leaderboard!)
Separate **original empirical work** from **affiliate/listicle consensus** without punishing good small personal blogs:
- **Positive Trust Signals (Original / Primary / Empirical):**
  - Primary/official domains or paths: `.gov`, `.edu`, `/docs`, `/reference`, `/legal`, `/opinions`, `/rfc`, `/changelog`, `/security`
  - Empirical benchmark & methodology cues in snippet/title: `benchmark`, `measured`, `latency`, `p95`, `p99`, `throughput`, `ops/sec`, `jobs/day`, `methodology`, `reproducible`, `github`, `dataset`, `we tested`, `ran for a month`, `results`, `raw data`, `table`, `n=`
  - First-person engineering experience: `"in production"`, `"our experiment"`, `"we ran"`, `"lessons learned"` (protects good small engineering blogs!)
- **Negative Trust Signals (SEO / Affiliate Spam):**
  - Listicle title patterns: `(?i)\b(top|best)\s+\d+\b`, `\b\d+\s+best\b`, `\bultimate guide\b`, `\branked\b`, `\bfor 202[0-9]\b`, `\bvs\.?\b.*\bwhich is better\b` (especially when combined with zero benchmark numbers!)
  - Affiliate / hype cues: `affiliate`, `commission`, `sponsored`, `promo code`, `discount`, `click here`, `game-changer`, `buy now`
  - Duplicate-consensus penalty: if 2+ candidates share nearly identical title/snippet n-grams AND match listicle patterns, penalize their trust (`-0.20` to `-0.35`) so 3 copied SEO lists don't gang up against 1 real engineer benchmark!
- Clamp `trust` strictly to `[0.0, 1.0]`.

#### 4. Freshness Boost (`B5`)
- If `freshness` contains `max_age_days`:
  - Boost candidates with recent `YYYY-MM-DD` dates (`age <= max_age_days`).
  - Strongly penalize candidates older than `max_age_days` (or with `dates_fn` returning `is_outdated=True`), unless it's clearly the only relevant primary source.
- Always attach the extracted `date` (`"YYYY-MM-DD"` or `None`) to `SearchCandidate`.

#### 5. `why` Field (`<= 300 chars`)
Write a concise, factual justification referencing the signals that placed the result there (e.g., `"Primary benchmark with p95 latency measurements; matches engineering role; updated 2026-11-18."`). Truncate strictly to 300 chars. Return at most **10** `SearchCandidate`s, best first.

---

## 4. Phase B: `server.py` — Thin Orchestrator & Hardening (Once Lanes 1–3 Merge)
Replace the Phase 1 BeautifulSoup fallbacks in [server.py](../server.py) with clean calls to:
1. **`POST /find`:**
   - Call `discovery.find_results(query, role, freshness, source, account, fetch_fn=fetcher.fetch_document, dates_fn=dates.extract_dates)`.
   - Convert to contract JSON, trim tail results if serialized size > **`65,536` bytes**.
2. **`POST /inspect`:**
   - `doc = fetcher.fetch_document(url, account, timeout_s=SOFT_TIMEOUT_S)`
   - `safety_res = safety.analyze_and_clean(doc.html, url)` (skip for binary PDFs)
   - `date_info = dates.extract_dates(doc.html, url)` (skip for binary PDFs; or run on extracted PDF text if desired)
   - `outline, slices_by_id, warnings = slicer.slice_document(doc, query, safety=safety_res, dates=date_info)`
   - Store `slices_by_id` in the bounded LRU cache keyed by `(url, _account_scope(account))`.
   - Enforce **`65,536` bytes**: if JSON exceeds cap, pop tail `outline` entries and append `WarningItem("partial", "Outline trimmed to fit 64 KiB cap.")`.
3. **`POST /open`:**
   - Lookup `(url, _account_scope(account))` in LRU cache; on cache miss, run `fetch → safety → dates → slice`.
   - If `slice_id` missing → return `404` JSON error `{"error": {"code": "not_found", "message": "slice_id not found"}}`.
   - Enforce **`262,144` bytes**: if content exceeds cap, truncate on a sentence boundary and append `WarningItem("partial", "Content truncated to fit 256 KiB cap.")`.
4. **Hardening Checks:**
   - **Zero credential leaks:** scrub `account.password` and `account.cookie` from all error messages, warnings, and logs.
   - **No 3xx redirects:** verify FastAPI never returns 301/302/307/308 on trailing slashes or errors.
   - **No hangs:** enforce `SOFT_TIMEOUT_S = 16.0` (well inside Flame's `20s` limit).
   - **Smoke check (use `PORT=8799`, NOT occupied `8787`!):**
     ```bash
     ENGINE_CMD=".venv/bin/python server.py --port 8799" \
     PORT=8799 \
     QUERY="Pine Harbor ferry weekend schedule" \
     bash run-benchmark.sh
     ```
   - **Practice runs:** Once smoke check + E2E tests pass, run `MODE=practice` (coordinate with team — **20 runs total**!) and inspect live `byBlocker` and `medianTokens`.

---

## 5. Test Plan (`tests/test_discovery_e2e.py`)

### Phase A (Run IMMEDIATELY with fake `fetch_fn` & `dates_fn`)
1. **`B6-1` (Job queues):** 3 copied `"Top 10 job queues for 2026"` SEO listicles vs 1 engineer blog post measuring p95 latency across 10k jobs/day → engineer benchmark ranks **`#1`** with higher `trust`!
2. **`B9-1` (*Mobile kitchen*, 3 roles):** Same query with `role="disaster relief"`, `role="open-air festival"`, `role="community cooking course"` → **3 distinct `#1` URLs**.
3. **`B9-2` (*Cloudflare Workers paid plan*, 3 roles):** `finance` → pricing page `#1`; `engineering` → CPU/memory limits page `#1`; `security` → V8 isolation/patch SLA page `#1`.
4. **`B5` freshness:** Old 2023 guide vs 2026 official docs with `freshness={"max_age_days": 90}` → 2026 docs `#1` with exact `YYYY-MM-DD`.
5. **URL integrity:** `<site>-abc123.sites.hack.produck.dev` URLs returned **unmodified**; `<= 10` results; `why <= 300 chars`.
6. **JSON & HTML `source.search_url`:** Both parsed cleanly; empty `source` with no API keys returns `[]`.

### Phase B (After Lanes 1–3 merge)
7. **Full FastAPI TestClient E2E:** `/find` → `/inspect` → `/open` on mock sites, verifying `64 KiB` / `256 KiB` byte caps, no 3xx, `account` scrubbing, LRU cache hit on `/open`, and `not_found` error shape.
8. **Official `run-benchmark.sh` smoke check** on `PORT=8799` → prints `Engine smoke check passed.`.

---

## 6. Relevant Readup Sources
- **`bm25s` Docs (fast local BM25 ranking):** https://github.com/xhluca/bm25s
- **FastAPI Testing & Middleware:** https://fastapi.tiangolo.com/tutorial/testing/
- **Flame Leaderboard & Runner:** https://bench.hack.produck.dev/board/flame · [run-benchmark.sh](../run-benchmark.sh)
- **LiveBrowseComp (2026 — recency impact):** https://arxiv.org/abs/2605.28721
- **Existing Baseline Server:** [server.py](../server.py)
- **Project Plan & Commercial Search Benchmarks:** [README.md](../README.md) · [COMMON.md](./COMMON.md)

---

## 7. Handoff Checklist for Tanish
- [ ] Phase A unit tests pass **before** integration using fake `fetch_fn` / `dates_fn`.
- [ ] `B6-1`, `B9-1`, `B9-2`, and `B5` ranking assertions all green.
- [ ] Phase B wires all 5 modules cleanly into `server.py` with byte/timeout/credential guards.
- [ ] `run-benchmark.sh` smoke check passes on `PORT=8799`.
- [ ] Coordinate team's `MODE=practice` runs (≤ 20 total) and save the **1 final run** for `>= 18:00 IST`.
