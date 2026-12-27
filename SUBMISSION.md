# 32-bit

**`agent-search/1` search engine for AI agents** — built for Quackathon × Hack the Flame 2.0 (Track 1: Search for Agents).

---

## What It Does

Standard web search dumps raw links or full-page HTML blobs onto an LLM's context window—breaking on dynamic JS threads, login-gated sources, prompt injections hidden in comments or user reviews, amendment drift, and SEO listicles.

`32-bit` implements the local `agent-search/1` HTTP contract on `http://127.0.0.1:8787` (zero HTTP 3xx redirects, `16.0s` soft timeout inside Flame's `20s` limit, credential scrubbing across logs and warnings) to return **verified, minimal-token, citation-grade slices**:

| Endpoint | Response Cap | Contract |
| --- | ---: | --- |
| `POST /find` | `64 KiB` | Accepts `{ contract, query, role?, freshness?, source?, account? }`; returns up to `10` ranked results (`url`, `title`, `date`, `trust`, `why ≤ 300 chars`). |
| `POST /inspect` | `64 KiB` | Accepts `{ contract, url, query, account? }`; returns up to `200` addressable outline items (`slice_id`, `kind: section\|table\|chart`, `title`, `tokens`) plus structured `warnings`. |
| `POST /open` | `256 KiB` | Accepts `{ contract, url, slice_id, account? }`; returns the verbatim slice (`content`, `date`, `warnings`) keyed to the exact snapshot inspected. |

`GET /health` returns `{"status": "ok", "contract": "agent-search/1"}`. Invalid contracts return HTTP `400` with `{"error": {"code": "unsupported", ...}}`. Warning codes follow `contracts.py`: `login_required`, `not_found`, `outdated`, `injection`, `partial`, `other` (details clipped to `300` chars).

---

## Architecture Overview

```mermaid
flowchart LR
    Runner["Agent / Flame Runner"] --> Server["server.py (FastAPI :8787)"]
    Server --> Disc["discovery.py (role, trust, freshness ranker)"]
    Disc --> OpenWeb["open_web.py (keyless public providers)"]
    Disc --> Fetch["fetcher.py (httpx fast path + Playwright)"]
    Server --> Cache["TTL LRU Caches (_page_cache, _variant_cache, _doc_cache)"]
    Cache -.miss.-> Fetch
    Fetch --> Safety["safety.py (zones + prompt-injection defense)"]
    Fetch --> Dates["dates.py (pub, amendment, suspension dates)"]
    Safety --> Slicer["slicer.py (HTML, PDF, JSON, XML slices)"]
    Dates --> Slicer
    Slicer --> Cache
    Slicer --> Server
```

### Module Roles

| Module | LOC | Responsibility |
| --- | ---: | --- |
| [`server.py`](server.py) | 763 | FastAPI orchestrator for `/health`, `/find`, `/inspect`, `/open`; validates `agent-search/1`, enforces `64`/`64`/`256 KiB` byte caps, `16.0s` soft timeout (`18.0s` for PDFs), zero 3xx redirects, TTL LRU caches, and `_MAX_CONCURRENT_HEAVY = 16` concurrency gating. |
| [`discovery.py`](discovery.py) | 1,654 | Queries `source.search_url` first (preserving ephemeral `<site>-<token>` URLs and scoped `account` auth); applies role-aware ranking, benchmark-over-SEO trust scoring, and freshness weighting. |
| [`open_web.py`](open_web.py) | 2,556 | Keyless open-web fallback providers when `source.search_url` is absent and no paid API key is set: SEC EDGAR (`data.sec.gov`), Harvard Caselaw (`static.case.law`), ACL Anthology, Cloudflare Docs (`.well-known/search` + `llms.txt`), Wikipedia MediaWiki API, and Nobel Prize API (`api.nobelprize.org`). |
| [`fetcher.py`](fetcher.py) | 1,201 | Pooled `httpx` fast path with manual redirect following (stripping cookies on cross-origin hops), transient `502`/`503`/`504` retries, XML parser detection, and selective escalation to a persistent Playwright worker for SPA shells, pagination/"load more", XHR-backed threads, and login forms. |
| [`safety.py`](safety.py) | 1,028 | DOM trust-zone labeling (`official`, `review`, `quoted`), hidden/comment/zero-width prompt-injection stripping, and `fast_analyze_and_clean` linear-time scanning for large HTML pages (preserving quoted researcher examples instead of blindly erasing them). |
| [`dates.py`](dates.py) | 760 | Extracts publication, updated, effective, amended, suspended, repealed, and future dates (`YYYY-MM-DD`) across JSON-LD, meta tags, PDF metadata, and statutory text; flags outdated pages. |
| [`slicer.py`](slicer.py) | 2,897 | Lossless HTML, PDF (`pymupdf`), and JSON slicing into query-ranked `section`, `table`, and `chart` slices with token estimates, excerpted untitled PDF headings, and boilerplate/promo demotion. |
| [`contracts.py`](contracts.py) | 151 | Shared dataclasses (`WarningItem`, `AccountCreds`, `FetchedDoc`, `SafetyResult`, `DateEvent`, `DateInfo`, `SliceItem`, `SearchCandidate`), hard caps, and credential scrubbing. |

---

## Key Engineering & Generality Highlights

Every highlight below corresponds directly to commits on `feat/full-engine` (`git log --oneline -n 20`):

- **Linear-time large-page sanitization (`dfcd048`, `a0c025f`):** Pages over `120,000` chars (outside `.sites.hack.produck.dev`) route through `safety.fast_analyze_and_clean()` instead of full BeautifulSoup DOM walks, paired with a 2-pass non-backtracking hidden-class scan (cutting large-page scan latency from `~1.3s` to `~250ms` on the reference Wikipedia page) and ISO-TZ `dateparser` pre-warming (`~1.6s` to `~5ms` on AWS docs). Safety checks are never skipped on large pages.
- **TTL-isolated caching (`dfcd048`, `9127883`):** Three lock-guarded `OrderedDict` caches (`TTL = 180.0s`) prevent cross-query contamination and stale `404`s:
  - `_page_cache` (max `128`) stores the full unpruned, uncompacted slice map keyed by `(url, account_scope)`.
  - `_variant_cache` (max `512`) isolates query-compacted table variants (e.g., `tbl-001~<hash>`) without overwriting base slice IDs.
  - `_doc_cache` (max `16`) coalesces concurrent fetches (such as multi-megabyte PDFs) via per-key fetch locks.
- **Bounded heavy concurrency (`9127883`):** `_MAX_CONCURRENT_HEAVY = 16` via an `asyncio.Semaphore` guards concurrent heavy `/inspect` requests against event-loop/CPU starvation.
- **Static-reference `httpx` retry (`e806d21`):** Known static reference hosts (`wikipedia.org`, `rfc-editor.org`, `iana.org`, `postgresql.org`, `peps.python.org`, `nobelprize.org`, `law.cornell.edu`) receive a longer `httpx` timeout and retry directly over `httpx` on transient `status == 0` blips instead of stalling the Playwright queue.
- **Untitled PDF page excerpts (`8c98ae9`):** PDF pages without a detected heading append a short content excerpt (up to `64` chars) to `Page N — <excerpt>` so outline scanning stays informative without opening every page.
- **XML parser detection (`0f4852b`):** Inputs beginning with `<?xml` (without `<html` in the first `1024` chars) switch from BeautifulSoup's `lxml` HTML parser to the `xml` (`lxml-xml`) parser inside `fetcher.py` helpers.
- **Promo/CTA blurb demotion (`0f4852b`):** Short (`<= 70` token) generic site-wide promo, newsletter, and footer CTA sections are down-ranked whenever substantive article slices exist (`>= 3` slices), keeping median tokens tight.
- **Multi-laureate Nobel query handling (`4387755`):** In `open_web.py`, `_search_nobel_prize` normally caps to `1` decisive laureate (or `2`), and now allows up to `3` results when the query explicitly asks for three laureates or a trio.
- **False-positive safety & ranking hygiene (`e30b16a`, `9127883`, `e806d21`, `7110b9b`, `b682b5e`, `166334d`, `9e05805`, `165e501`, `bd40bfb`):** Tightened hidden-style and exfiltration regexes on technical specs/cloud docs, preserved verbatim child limit/range bounds and numeric precision/storage lines, and prioritized primary pricing tables over narrative examples or add-on sub-products.
- **Repeatable verification:** `51/51` offline unit tests (`OPEN_WEB_FALLBACK=0 .venv/bin/python -m unittest discover -s tests`, covering `test_discovery.py`, `test_e2e_server.py`, `test_fetcher.py`, and `test_safety_dates.py`) plus [`scripts/check_engine_quality.py`](scripts/check_engine_quality.py) for zero-secret offline + live HTTP contract validation.

---

## Benchmark Results

### Latest Verified Practice Run (R49, commit `e7d48dc`)

| Summary Metric | Value |
| --- | --- |
| **Solved** | **47 / 55** |
| **Median tokens** | **957** |
| **Request errors** | **0 / 404** requests |

| Category | Solved | Notes |
| --- | ---: | --- |
| **B1** | 15 / 15 | Full pass |
| **B2** | 9 / 9 | Full pass |
| **B3** | 2 / 2 | Full pass |
| **B4** | 1 / 1 | Full pass |
| **B5** | 5 / 6 | 1 `missing_fact` |
| **B6** | 1 / 1 | Full pass |
| **B7** | 7 / 8 | 1 `missing_fact` |
| **B9** | 1 / 4 | 3 `missing_fact` |
| **B10** | 6 / 9 | 3 `missing_fact` |
| **Total** | **47 / 55** | **8 `missing_fact` remaining (`0` errors)** |

> **Honest note on remaining gaps:** All `8` unsolved tasks in R43 are `missing_fact` misses rather than crashes, timeouts, or schema errors (`0` errors across `404` requests). The misses concentrate in `B9` (`3` of `8`, multi-facet/role-conditioned pricing & spec extraction) and `B10` (`3` of `8`), plus `1` each in `B5` and `B7`. Post-R43 generality commits (`8c98ae9`, `0f4852b`, `4387755`) target untitled PDF navigation, XML/CTA noise, and 3-laureate queries without hardcoding run answers.

### Official Final Run (`MODE=final`, commit `e7d48dc`)

| Metric | Value |
| --- | --- |
| **Solved** | **14 / 51** *(hidden private benchmark tasks)* |
| **Median tokens** | **862** |
| **Requests / timeouts** | **595** reqs (`76` `/find`, `224` `/inspect`, `295` `/open`), **3** `/inspect` timeouts (`howtogeek.com`, `tc39.es/ecma262/`, `github.com/tc39/ecma262/pull/2997`), `0` empty `/find`, `10` empty `/inspect` |

| Category | Solved |
| --- | ---: |
| **B1** | 4 / 9 |
| **B2** | 2 / 7 |
| **B3** | 1 / 5 |
| **B4** | 1 / 4 |
| **B5** | 1 / 4 |
| **B6** | 0 / 4 |
| **B7** | 4 / 6 |
| **B8** | 0 / 1 |
| **B9** | 0 / 4 |
| **B10** | 1 / 7 |
| **Total** | **14 / 51** |

> **Honest generalization takeaway:** `e7d48dc` reproduced **`47/55`** (`957t`, `0/404` errors) on public practice (`R49`), and scored **`14/51`** (`862t`) on the unseen 51-task private final suite. The drop reflects real overfitting to the practice source families (Wikipedia, SEC, RFC, PEP, Nobel, AWS/GCP/Cloudflare) versus novel private sites (`tc39.es`, unseen JS/multi-hop/consensus/role tasks), plus `3` large-page/slow-host timeouts and `10` empty outlines on `/inspect`.

---

## How We Used Produck

All rows below are reproduced verbatim from [`PRODUCK.md`](PRODUCK.md):

| Date (IST) | Step | Tool / Command | Observed Result |
| --- | --- | --- | --- |
| 2026-12-26 | Harness pairing & health check | `produck_status` (prior check) | `16/16` PASS (`daemon and token`, `PII model`, `trace upload`, `dashboard link: linked`, `Antigravity plugin`, `hosted judge`). |
| 2026-12-26 | Open shared hackathon brief | `/produck:draw-theme` (`produck_draw_theme`) | Completed; theme displayed in session. |
| 2026-12-26 | Personal workflow recall | `produck_search_personal_workflows` | Returned 1 local workflow (`produck-inspect-local-mcp-tool-definition`, unrelated). |
| 2026-12-26 | Network workflow discovery (2 distinct queries) | `produck_search_network_services` | Returned `services: []` for both FastAPI/HTTP API verification queries; proceeded independently per `find-workflow`. |
| 2026-12-26 | Repeatable offline + live quality check | `OPEN_WEB_FALLBACK=0 .venv/bin/python -m unittest discover -s tests` + live `/health`, invalid-contract `400`, `/find`, `/inspect`, `/open` against `https://peps.python.org/pep-0585/` | `51/51` unit tests OK (`23.184s`); `HEALTH: 200`, `BAD_CONTRACT: 400 unsupported`, `FIND: 200` (1 hit, `trust=0.72`, `warnings=[]`), `INSPECT: 200` (12 slices, `sec-003`, `warnings=[]`), `OPEN: 200` (`641` chars, `warnings=[]`); server stopped cleanly (`PORT_8799_FREE`). |
| 2026-12-26 | Workflow save nomination (prior session) | `produck_propose_workflow_save` | Blocked with `HTTP 422` (*sensitive content* safeguard triggered because earlier turns in that conversation contained user-supplied API keys). |
| 2026-12-26 | Post-nomination diagnostic | `produck_status` & `~/.produck/bin/produck doctor` | `14/16` PASS; `WARN historical task errors` (`1` sensitive-content rejection from above); `FAIL PII model` (`GET http://127.0.0.1:7457/mask-check`, `UND_ERR_SOCKET`). |

### Pending Clean-Session Workflow Replay

- **Saved workflow `<variant-id>`:** `[PENDING]` *(record from `~/.produck/bin/produck journeys` after running `scripts/check_engine_quality.py` in a clean session with zero credentials)*
- **`produck check <variant-id>` replay output:** `[PENDING]` *(target: `scripts/check_engine_quality.py --url https://www.postgresql.org/docs/18/datatype-numeric.html --query "PostgreSQL 18 numeric types"`)*

---

## Quick Reproduce

Run from the repository root with the project virtualenv (`.venv/bin/python`) and Node.js 22+ (for `run-benchmark.sh`):

```bash
# 1. Offline unit tests (51/51) + live /health, 400 bad-contract, /find, /inspect, /open smoke check
.venv/bin/python scripts/check_engine_quality.py

# 2. Official Flame smoke check (local, does not consume practice/final runs)
ENGINE_CMD=".venv/bin/python server.py --port 8787" PORT=8787 \
  QUERY="Pine Harbor ferry weekend schedule" MODE=check bash run-benchmark.sh
```

No secrets, API keys, or private handles are required for either command.
