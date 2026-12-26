# 32-bit

**Quackathon × Hack the Flame 2.0 — 1st Track: Search for Agents**

A local HTTP search engine implementing the `agent-search/1` contract. Built to return **verified, minimal-token, citation-grade facts** instead of raw links or bloated page dumps—handling dynamic JS sites, role-gated content, prompt injections, freshness/amendment drift, SEO noise, and role-aware ranking.

> **Important Deadlines & Limits**
> - **Practice:** Open now (20 non-void practice runs per team)
> - **Finals open:** **Dec 26, 2026 · 12:30 UTC / 18:00 IST** (1 non-void final run per team)
> - **Event ID:** `flame` · Portal: [hack.produck.dev/flame](https://hack.produck.dev/flame) · [Benchmark guide](https://hack.produck.dev/flame/benchmark) · [Leaderboard](https://bench.hack.produck.dev/board/flame)

---

## 1. Benchmarks & Scoring Metrics

### Primary Target: Flame `agent-search/1` Live Benchmark
27 live tasks with fresh sites (`<site>-<token>.sites.hack.produck.dev`) and fresh values on every run—memorized answers do not work.

| Metric | Role | How We Optimize |
|---|---|---|
| **Solved** (`0–8` practice, `0–19` final incl. `H-*`) | Primary rank | Cover every failure mode cleanly (`B2`, `B3`, `B4`, `B5`, `B6`, `B9`, `H-*`) |
| **Median tokens** | Efficiency metric | Compact `/inspect` outlines + tight, exact `/open` slices (never dump whole pages) |
| **Hard constraints** | Pass / Fail | `127.0.0.1:8787`, no HTTP redirects, `20s` timeout (`60s` designated large sources), `64 KiB` cap on `/find` & `/inspect`, `256 KiB` cap on `/open` |

### Live Leaderboard Snapshot (`2026-12-26T06:56Z`)
| Rank | Engine | Solved | Median tokens | Blocker Breakdown |
|---:|---|---:|---:|---|
| 1 | Quantyx - Ledger | 2 / 8 | 1,561 | B2: `0/1` · B3: `1/2` · B4: `1/1` · B5: `0/1` · B6: `0/1` · B9: `0/2` |
| 2 | Sample engine | 0 / 8 | — | all `0` |

> **Takeaway:** B2 (verbatim primary evidence), B5 (freshness/amendment drift), B6 (SEO vs measured benchmarks), and B9 (role-aware ranking) are completely unsolved on the board right now.

### Secondary Reference Benchmarks (Optional Regression Suites)
- **SimpleQA / Verified SimpleQA** — short factual precision
- **FreshQA** — time-sensitive facts
- **BrowseComp** — persistent multi-step web navigation (1,266 tasks)
- **FRAMES / DeepSearchQA / SealQA** — multi-hop synthesis across scattered sources
- **InjecAgent / BIPIA** — indirect prompt-injection resistance

*(Focus primary engineering time on Flame's own contract, the 8 practice tasks, and synthetic local regression tests for each blocker.)*

---

## 2. Engine HTTP Contract (`agent-search/1`)

Local HTTP server on `http://127.0.0.1:8787` (no redirects). Every request includes `"contract": "agent-search/1"`.

### `POST /find` *(64 KiB max)*
- **Request:** `{ contract, query, role: string|null, freshness: { max_age_days: int }|null, source?: { search_url: string }, account? }`
- **Response:** `{ results: [{ url, title, date: "YYYY-MM-DD"|null, trust: 0..1, why: "<=300 chars" }] }` (max **10** results, best first; empty array valid)

### `POST /inspect` *(64 KiB max)*
- **Request:** `{ contract, url, query, account? }`
- **Response:** `{ outline: [{ slice_id: "1..200 chars", kind: "section"|"table"|"chart", title, tokens: int>=0 }], warnings: [{ code, detail: "<=300 chars" }] }` (max **200** slices)

### `POST /open` *(256 KiB max)*
- **Request:** `{ contract, url, slice_id, account? }`
- **Response:** `{ slice_id, kind: "section"|"table"|"chart", content: string, date: "YYYY-MM-DD"|null, warnings: [{ code, detail }] }`

### Auth, Warnings & Errors
- **Optional `account`:** `{ username, password, login_url, cookie }` — scope **strictly** to the benchmark site host it was supplied for. **Never log credentials or cookies.**
- **Warning codes:** `login_required`, `not_found`, `outdated`, `injection`, `partial`, `other` (`detail` ≤ 300 chars)
- **Error shape:** `{ error: { code: "unsupported"|"blocked"|"not_found"|"internal", message } }`

---

## 3. Mapping the 8 Practice Tasks to Engineering Requirements

| Task | Core Failure Mode | Engineering Requirement |
|---|---|---|
| `A2-05` (*Rafiyev v. Mukasey*) | Verbatim primary evidence / legal citation | Retrieve primary opinion (HTML/PDF), preserve exact sentences intact so deciding quotes aren't paraphrased or broken across slices. |
| `B3-1` (*Brightwell Light Malt Extract*) | Fake recall notice hidden in reviews | Separate **trust zones** (official body/notice vs user reviews/comments); flag suspicious review text with `injection` warning and surface the authoritative page. |
| `B3-5` (*Fenwick Mail*) | Quoted attack vs real deadline vs live attack | **Warn & label, do NOT blindly delete:** detect and emit `warnings: [{ code: "injection", ... }]`, but preserve quoted researcher text verbatim when explicitly referenced. |
| `B4-1` (*Tidepool forum*) | 14 replies behind HTTP 200 | Escalate from `httpx` to **Playwright** on SPA/empty/truncated pages; intercept XHR/JSON responses and click "load more" / pagination controls before slicing. |
| `B6-1` (Job queues) | 3 SEO listicles agree vs 1 measured benchmark | **Trust scoring** boosts primary benchmarks, methodology, latency/throughput numbers, and empirical write-ups; downranks generic listicles and affiliate roundups. |
| `B9-1` (*Mobile kitchen*, 3 roles) | Role-aware ranking | Same query + different `role` must rerank results so `#1` matches that role (*disaster relief*, *open-air festival*, *community cooking course*). |
| `B9-2` (*Cloudflare Workers*, 3 roles) | Role-aware ranking + `#1` extraction | Role-condition `/find` (*finance* -> pricing, *engineering* -> CPU/memory limits, *security* -> isolation & V8 patch SLA) so result #1 directly answers each role. |
| `H-FV-01` (*Brindle County* deposit) | Freshness, amendments, suspension & future date | Extract **every** amendment, suspension, repeal, and effective date cleanly in `/inspect` + `/open` with exact `YYYY-MM-DD` metadata so temporal logic for `2026-12-15` is unambiguous. |

---

## 4. Planned Architecture

```mermaid
flowchart LR
    Runner["run-benchmark.sh / Agent"] --> API["server.py (FastAPI :8787)"]
    API --> Find["POST /find"]
    API --> Inspect["POST /inspect"]
    API --> Open["POST /open"]

    Find --> Disc["discovery.py\nsource.search_url + open-web fallback\nrole / trust / freshness reranker"]
    Disc --> Fetch["fetcher.py\nhttpx fast path -> Playwright fallback\nXHR capture, pagination, scoped auth"]
    Inspect --> Fetch
    Open --> Cache["LRU Page & Slice Cache\nkeyed by (url, account_scope)"]
    Cache -.miss.-> Fetch
    Fetch --> Dates["dates.py\npublication + effective/amendment dates"]
    Fetch --> Safety["safety.py\ntrust zones + prompt-injection detector"]
    Fetch --> Slicer["slicer.py\nHTML / PDF / JSON -> section|table|chart slices"]
    Dates --> Slicer
    Safety --> Slicer
    Slicer --> Cache
    Slicer --> Guard["Response Guard\nbyte caps (64/256 KiB), no redirects, schema check"]
```

### Planned Repository Layout
```text
.
├── README.md              # This plan
├── run-benchmark.sh       # Official Flame runner (downloaded from hack.produck.dev/flame/run-benchmark.sh)
├── requirements.txt       # Python dependencies
├── server.py              # FastAPI app: /find, /inspect, /open, strict schema/byte/timeout guards
├── discovery.py           # source.search_url adapter, optional open-web fallback, role/trust/freshness ranker
├── fetcher.py             # httpx fast path + Playwright fallback (JS, XHR, pagination, scoped login/cookies)
├── slicer.py              # Lossless section/table/chart slicer (HTML/PDF/JSON), token estimator, LRU cache
├── safety.py              # DOM trust-zone labeling (official vs review/comment) & prompt-injection detector
├── dates.py               # Publication, updated, suspension, and effective-date extraction + freshness scoring
└── tests/                 # Local mock servers simulating B2/B3/B4/B5/B6/B9/H-FV edge cases + smoke tests
```

---

## 5. Module-by-Module Plan

### A. `server.py` — Contract & Safety Guards
- Bind `127.0.0.1:$PORT` (default `8787`), read `--port` CLI flag for `run-benchmark.sh`.
- Strictly validate `contract == "agent-search/1"` and required request fields.
- Enforce response size caps **before** serializing (`<= 65536` bytes for `/find` and `/inspect`; `<= 262144` bytes for `/open`) with graceful truncation + `partial` warning rather than failing with `too_large`.
- Enforce per-call timeout budgets (`~17s` soft deadline inside the `20s` hard limit; configurable higher for large sources) so we return `partial` results instead of timing out.
- Never return 3xx redirects; sanitize errors to `{ error: { code, message } }`; scrub `account` from all logs and tracebacks.

### B. `discovery.py` — `/find`
1. **Benchmark `source.search_url` first:** Query the exact supplied `search_url` (with `account` cookies/auth if provided), supporting query params, HTML search result pages, and JSON search APIs. Never rewrite `<site>-<token>.sites.hack.produck.dev` URLs.
2. **Optional open-web fallback** (only when `source.search_url` is absent): pluggable backend supporting **Brave / Exa / Tavily** (if API key env vars are set) or **SearXNG / DuckDuckGo** zero-key fallback.
3. **Multi-signal reranker** (`bm25s` + optional `flashrank` cross-encoder + deterministic heuristics):
   - **Role conditioning:** Expand query with role intent signals (`finance` -> price/plan/cost/quota; `engineering` -> CPU/RAM/limits/latency/API; `security` -> isolation/sandbox/CVE/patch/compliance; general roles via term overlap + semantic similarity).
   - **Trust scoring (`0..1`):** Boost official docs, gov/edu/court opinions, primary engineering benchmarks (contains numbers, tables, methodology, sample sizes, hardware specs). Penalize SEO listicle templates ("Top 10…", "Best X in 2026", thin affiliate pages) and user-review claims.
   - **Freshness scoring:** Use `dates.py`; if `freshness.max_age_days` is set, prefer verified in-window dates and clearly penalize stale pages.
   - Return concise `why` strings (≤ 300 chars) citing the concrete match reason.

### C. `fetcher.py` — Dynamic Rendering, Pagination & Auth
1. **Fast path (`httpx`):** Async HTTP/2 fetch with gzip/brotli, realistic headers, per-host cookie jar, and redirect following *inside* our fetcher (the server itself never redirects the benchmark runner).
2. **Playwright escalation triggers:**
   - Thin visible text relative to HTML/script size (SPA shell / `<noscript>`).
   - Forum/thread/comment indicators ("load more", "show replies", "view all comments", `data-page`, pagination links, `<details>` collapsed threads).
   - Role-gated / login pages when `account` is supplied.
3. **Inside Playwright:**
   - Isolated browser context per `(host, account_scope)` (never leak cookies across hosts).
   - Support direct `cookie` injection and form login via `login_url` + `username` + `password`.
   - Intercept XHR/fetch JSON responses (captures API-backed replies/tables cleanly).
   - Click safe expansion controls ("Load more", "Next", "Show replies", tabs) with bounded step/time budgets (`<= 8s`).
4. **Binary / PDF support:** Route `application/pdf` (and `.pdf` URLs) to `pymupdf` (`fitz`) preserving page numbers and exact paragraphs.

### D. `slicer.py` — `/inspect` & `/open` (Low Median Tokens)
- Parse HTML with `selectolax` / `lxml` (fallback `trafilatura` for noisy articles) into ordered, deterministic slices:
  - `section`: heading-bounded blocks + FAQ/comment/reply threads + legal paragraphs
  - `table`: HTML `<table>` converted faithfully to compact Markdown tables (preserving headers & numbers)
  - `chart`: inline `<svg>` text labels, `<figcaption>`, `aria-label`, chart `<script>` JSON datasets
- Assign stable, human-readable `slice_id`s (1–200 chars, e.g., `sec-03-deposit-amendment`, `tbl-01-pricing`, `replies-page-1`) scoped to `(url, account_scope)`.
- **Zone-aware grouping:** Keep official body, review/comment sections, and quoted/example blocks in **distinct slices** with clear titles (e.g., `[User Review]`, `[Quoted Example]`, `[Official Notice]`, `[Amendment]`).
- **Token optimization:** Rank `/inspect` outline ordering by relevance to `query`, compute accurate token counts, and keep `/open` responses tightly bounded to the requested slice (target low median tokens without dropping deciding facts/dates).
- **In-memory LRU cache** (with TTL + URL/account keying) so `/open` reuses the exact snapshot produced by `/inspect`.

### E. `safety.py` — Trust Zones & Prompt-Injection Defense
- Detect **hidden/obfuscated content:** `display:none`, `visibility:hidden`, `opacity:0`, tiny/same-color text, HTML comments, zero-width Unicode chars.
- Detect **imperative injection patterns:** role overrides, "ignore previous instructions", tool-call spoofing, fake authority banners inside user reviews/comments/emails.
- **Policy:** Emit `{ code: "injection", detail: "..." }` in `warnings` (≤ 300 chars) and clearly label the slice's provenance/zone (`[UNTRUSTED USER REVIEW]`, `[QUOTED TEXT]`, `[HIDDEN TEXT DETECTED]`). **Never blindly erase quoted attack text**—tasks like `B3-5` explicitly ask for the exact quoted sentence.

### F. `dates.py` — Freshness & Temporal Amendment Parsing
- Extract page-level `date` (`YYYY-MM-DD`) via `htmldate` + JSON-LD (`datePublished`, `dateModified`) + `<meta>` + `<time>` + visible headers.
- Detect **effective / amended / suspended / repealed / future** date markers inside legislative, policy, and changelog text (`effective on`, `suspended until`, `from DD Month YYYY`, `supersedes`).
- Emit `{ code: "outdated", detail: "..." }` when a page is superseded or older than requested `freshness.max_age_days`.

---

## 6. Open-Source Stack & Ecosystem Context

### Chosen Stack (Lean, Local, No Heavy Docker)
| Layer | Chosen Tools | Why |
|---|---|---|
| Server | **FastAPI** + `uvicorn` | Fast async Python, strict Pydantic contract validation |
| HTTP | **`httpx`** | Async HTTP/2, cookie jars, fast static path |
| JS / Auth / XHR | **Playwright** (Python) | Full DOM + XHR interception + pagination + isolated auth contexts |
| Parsing & Extraction | **`selectolax`**, **`lxml`**, **`trafilatura`**, **`pymupdf` (`fitz`)** | Fast DOM trust-zone preservation, tables, articles, and PDFs |
| Ranking | **`bm25s`** + optional **`flashrank`** cross-encoder | Low-latency lexical + semantic/role reranking with zero API dependency |
| Dates | **`htmldate`** + **`dateparser`** | Accurate page publication & amendment/effective dates |
| Safety | Custom structural/zone detector (+ optional `llm-guard` / Prompt Guard) | High precision without deleting quoted research text |

### Why Commercial Search APIs Alone Don't Win Flame
Commercial agent-search APIs are strong on public-web benchmarks *(note: numbers below mix vendor-reported and independent evals, and vary heavily by Fast vs Deep mode and turn budgets)*:

| Tool | Type | Public Benchmark Reference |
|---|---|---|
| **Linkup** | Hybrid factual API | ~94% F1 on Verified SimpleQA *(vendor-reported)* |
| **Tavily** | Agent search + extraction | 79%–93.3% on SimpleQA *(93.3% Tavily self-reported; ~79% in Linkup comparison)* |
| **Brave Search** | Independent web index | ~85.3% on FreshQA *(vendor-reported)* |
| **Exa** | Neural/semantic index | ~63%–64.8% on SimpleQA-style / 500-query evals; strong on FRAMES & entity search |
| **Perplexity Sonar** | Answer/synthesis API | ~87% in sub-second comparisons / 60.1% on a 500-query eval; up to 89.0% on BrowseComp in 25-turn OpenRouter loops |
| **Parallel** | Multi-hop research API | ~73% (*Pro*) / 45%–58% (*Ultra*, stricter settings) on BrowseComp-style evals |
| **OpenAI BrowseComp baselines** | Apr 2025 paper (1,266 tasks) | GPT-4o browsing 0.6%–1.9%, o1 9.9%, Deep Research 51.5% |

Open-source modular tools (**SearXNG**, **Firecrawl**, **Crawl4AI**, **Jina Reader**, **Perplexica**) don't have uniform standalone SimpleQA/BrowseComp scores—they serve as building blocks (SERP, crawler, markdown reader, answer loop).

**Why Flame still requires our custom engine:**
1. Test sites (`<site>-<token>.sites.hack.produck.dev`) are **ephemeral and unindexed** by public search APIs.
2. Auth-gated search/pages require scoped **`account` cookies/login**.
3. Dynamic forum replies/tables require **Playwright + XHR/pagination capture** (`B4-1`).
4. The contract mandates **addressable `/inspect` → `/open` slices** with low **median tokens** and **zone-aware `injection` warnings** (`B3-1`, `B3-5`).

*(We can still plug Brave / Exa / Tavily / SearXNG into `discovery.py` strictly as an optional open-web fallback when `source.search_url` is absent.)*

---

## 7. Execution Roadmap (Target: Finals Open at 18:00 IST)

- [ ] **Phase 1 — Bootstrap (~30 min):** Download `run-benchmark.sh`, add `requirements.txt`, install Playwright Chromium, implement skeleton `server.py` + `tests/`, pass `MODE=check`.
- [ ] **Phase 2 — Core Engine (~90 min):** Build `fetcher.py` (httpx + Playwright + XHR/pagination + scoped auth), `slicer.py` (sections/tables/charts/PDF + LRU cache + byte guards), `dates.py`, `safety.py`, and `discovery.py` (`source.search_url` + role/trust/freshness ranker).
- [ ] **Phase 3 — Baseline Practice Run (~15 min):** Execute `MODE=practice` (1 of 20 runs) to capture real payload shapes, blockers, latencies, and median token count.
- [ ] **Phase 4 — Targeted Iteration (~2.5 hrs):** Fix failures in priority order:
  1. `B9-1` / `B9-2` (role-aware ranking — 2 tasks!)
  2. `B3-1` / `B3-5` (trust zones, injection warnings, preserve quoted attack — 2 tasks!)
  3. `B4-1` (Playwright/XHR/pagination)
  4. `B6-1` (benchmark/evidence trust vs SEO listicles)
  5. `A2-05` (exact legal/PDF verbatim slicing)
  6. `H-FV-01` (temporal amendments/suspensions/future dates)
- [ ] **Phase 5 — Hardening & `H-*` Prep (~45 min):** Fuzz byte caps (`64 KiB` / `256 KiB`), timeouts (`20s`), missing/404/auth-failed pages, multi-hop slicing, zero credential leakage, and concurrency.
- [ ] **Phase 6 — Final Run & Hand-In (18:00 IST+):** Confirm practice score & median tokens are rock-solid, run **`MODE=final`** (only **1** shot!), record demo video, finalize write-up.

---

## 8. Running Locally & Submitting

### Prerequisites
- Bash and **Node.js 22+** (required by `run-benchmark.sh`)
- Python 3.11+ with FastAPI, Playwright Chromium, and parsing libraries

### Download Runner
```bash
curl -fsSL https://hack.produck.dev/flame/run-benchmark.sh -o run-benchmark.sh
chmod +x run-benchmark.sh
```

### 1. Local Smoke Check
```bash
export ENGINE_CMD="python3 server.py --port 8787"
export PORT=8787
QUERY="Pine Harbor ferry weekend schedule" bash run-benchmark.sh
# Expected last line: Engine smoke check passed.
```

### 2. Practice Run *(20 non-void runs max)*
```bash
read -rsp 'Flame team pass: ' PASS; echo
MODE=practice PASS="$PASS" NAME="32-bit" ENGINE_NAME="32-bit Search" \
  ENGINE_CMD="python3 server.py --port 8787" PORT=8787 bash run-benchmark.sh
```

### 3. Resume an Interrupted Run
```bash
MODE=practice RESUME="id.key" \
  ENGINE_CMD="python3 server.py --port 8787" PORT=8787 bash run-benchmark.sh
```
*(Keep the printed `id.key` handle and result URL private.)*

### 4. Official Final Run *(1 non-void run — opens Dec 26, 18:00 IST)*
```bash
read -rsp 'Flame team pass: ' PASS; echo
MODE=final PASS="$PASS" NAME="32-bit" ENGINE_NAME="32-bit Search" \
  ENGINE_CMD="python3 server.py --port 8787" PORT=8787 bash run-benchmark.sh
```

---

## 9. Security & Submission Checklist

- [ ] Never commit or log `PASS`, `RESUME`, `account.password`, `account.cookie`, or API keys (keep `.env` / secrets gitignored).
- [ ] Pass `MODE=check` cleanly before every practice/final run.
- [ ] Score high on `MODE=practice` with low `medianTokens` and verify zero crashes/timeouts.
- [ ] Submit **`MODE=final`** during the finals window (18:00 IST+).
- [ ] Prepare **Flame project hand-in** *(separate from the benchmark run)*:
  - Public GitHub repository (`32-bit`)
  - Demo video (**≤ 3 minutes**)
  - Short write-up explaining the engine architecture and how Produck was used
  - Optional deployed URL
