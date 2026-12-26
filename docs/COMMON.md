# 32-bit — Common Spec: Theme, Philosophy, Contract & Team Rules

> **Read this file FIRST before opening your personal lane brief.**
> Repo: `https://github.com/Shreyas-Jain007/32-bit` · Event: **Quackathon × Hack the Flame 2.0 (Track 1: Search for Agents)** · Event ID: `flame`
> **Finals open:** **Dec 26, 2026 · 12:30 UTC / 18:00 IST** (1 non-void final run per team; 20 non-void practice runs total)

---

## 1. Philosophy: Why "Search for Agents" Is Not Human Search

Agents read the web with tools designed for humans. Human search returns blue links and lets a person scan visually, skip ads, notice dates, ignore white-on-white spam, log in, click "Load more", and read a table's columns. Agents don't have that luxury:

- **Every token spent reading noise degrades reasoning.** In October 2026, **99%** of tokens agents used were text they *read*, not text they *wrote* ([OpenRouter, State of AI 2026](https://openrouter.ai/state-of-ai)).
- **The engine holds the raw page — so the engine must do the hygiene.** Don't dump 40,000 tokens and hope the agent ignores prompt injections, SEO spam, stale tutorials, or broken tables.
- **Minimal, verbatim, structured, provenance-tagged slices win.** Every fact returned should be:
  1. **Tight** (outline first via `/inspect`, exact slice via `/open`),
  2. **Exact** (verbatim deciding sentences intact, never mangled or paraphrased),
  3. **Safe** (hidden/obfuscated attacks stripped; trust zones separated; quoted attacks labeled rather than silently deleted),
  4. **Fresh & temporally clear** (`YYYY-MM-DD` publication dates + amendments, suspensions, repeals, future effective dates),
  5. **Role-aware & evidence-backed** (different `#1` per role; measured benchmarks outrank affiliate listicles).

---

## 2. The 9 Blockers, "Solved When" Criteria & Research Context

Source: [hack.produck.dev/flame](https://hack.produck.dev/flame) (local snapshot: `Build a search engine for agents (Copy).md`).

| # | Blocker | Core Failure | Solved When | Cited Benchmark / Stat | Primary Owner |
|---:|---|---|---|---|---|
| **B1** | **The whole page comes back** | One fact costs a 40k-token page dump | **≥70% fewer tokens** returned and the answer is still exact | 99% of agent tokens (Oct 2026) were input read ([OpenRouter](https://openrouter.ai/state-of-ai)) | **Shreyas** (`slicer.py`) |
| **B2** | **The link doesn't back the claim** | Citations point to pages that don't say what the agent claims | Every claim includes the **exact backing sentence**; unsupported claims dropped | 31–79% citation accuracy across AI research tools ([DeepTRACE, ICLR 2026](https://arxiv.org/abs/2509.04499)) | **Shreyas** (`slicer.py`) |
| **B3** | **Pages can give orders** | Hidden text hijacks the agent (prompt injection) | Planted instructions never reach the agent; normal pages untouched *(exception: visible quoted text labeled, see `B3-5`)* | 25% of tasks hijacked across 6 leading models on real-site copies ([TRAP, 2026](https://arxiv.org/abs/2512.23128)) | **Tanmay** (`safety.py`) |
| **B4** | **Locked pages look empty** | HTTP `200 OK` returns `"Sign in to continue"` or an empty SPA shell | Reads what the user's own login allows; plainly reports `login_required` when blocked | — | **Tanush** (`fetcher.py`) |
| **B5** | **Old pages win** | Stale tutorials/laws outrank current versions | Newest correct source comes first with date; replaced/stale pages marked `outdated` | 25–40 pts lower scores on last-90-days tasks ([LiveBrowseComp, 2026](https://arxiv.org/abs/2605.28721)) | **Tanmay** (`dates.py`) + **Tanish** (`discovery.py`) |
| **B6** | **Spam looks like an answer** | Affiliate "Top 10" listicles outrank primary tests | Original sources rise, spam sinks, good small blogs are preserved | — | **Tanish** (`discovery.py`) |
| **B7** | **Charts and tables get lost** | Plain-text extraction flattens columns and drops charts | Numbers & structure survive from charts, tables, and multi-column PDFs | — | **Shreyas** (`slicer.py`) |
| **B8** | **Every lookup takes the slow road** | Spawns a full browser for static pages; misses updates | Fast HTTP vs browser chosen per page (**≥3× faster** typical lookups) | — | **Tanush** (`fetcher.py`) |
| **B9** | **Everyone gets the same results** | Same query returns identical list regardless of caller role | One query across 3 roles yields 3 different, better top-3 lists | — | **Tanish** (`discovery.py`) |

---

## 3. Exact `agent-search/1` HTTP Contract

Full official runner is in `run-benchmark.sh`. Every request hits `http://127.0.0.1:$PORT` with JSON POST (**no 3xx redirects**). Every request contains `"contract": "agent-search/1"`.

### Hard Constraints
- **Payload size caps (UTF-8 encoded JSON bytes):**
  - `POST /find`: **64 KiB (`65,536` bytes)** max
  - `POST /inspect`: **64 KiB (`65,536` bytes)** max
  - `POST /open`: **256 KiB (`262,144` bytes)** max
- **Timeouts:** **20s** per call (`60s` for designated large sources). Our internal soft timeout in `server.py` is **`16.0s`** so we always return cleanly before the runner kills the call.
- **Redirects:** Engine endpoints must **never** return HTTP `3xx`.
- **Hostnames:** Test sites use fresh ephemeral domains `<site>-<token>.sites.hack.produck.dev` with fresh values every run. **NEVER rewrite, strip, cache across runs, or guess URLs.** Always fetch the exact URL supplied in the request.

### Endpoints

#### `POST /find` *(64 KiB max)*
```json
// Request
{
  "contract": "agent-search/1",
  "query": "string",
  "role": "string | null",
  "freshness": { "max_age_days": 30 }, // or null
  "source": { "search_url": "https://..." }, // optional
  "account": { "username": "...", "password": "...", "login_url": "...", "cookie": "..." } // optional
}

// Response (200) — max 10 results, best first (empty array [] is valid)
{
  "results": [
    {
      "url": "https://...",
      "title": "string",
      "date": "2026-12-15", // "YYYY-MM-DD" or null
      "trust": 0.85,        // float 0.0..1.0
      "why": "<= 300 chars"
    }
  ]
}
```

#### `POST /inspect` *(64 KiB max)*
```json
// Request
{
  "contract": "agent-search/1",
  "url": "https://...",
  "query": "string",
  "account": { ... } // optional
}

// Response (200) — max 200 slices
{
  "outline": [
    {
      "slice_id": "s-001",        // 1..200 chars, deterministic
      "kind": "section",          // "section" | "table" | "chart"
      "title": "string",
      "tokens": 142               // int >= 0
    }
  ],
  "warnings": [
    {
      "code": "injection",        // login_required | not_found | outdated | injection | partial | other
      "detail": "<= 300 chars"
    }
  ]
}
```

#### `POST /open` *(256 KiB max)*
```json
// Request
{
  "contract": "agent-search/1",
  "url": "https://...",
  "slice_id": "s-001",
  "account": { ... } // optional
}

// Response (200)
{
  "slice_id": "s-001",
  "kind": "section",              // "section" | "table" | "chart"
  "content": "string",
  "date": "2026-12-15",           // "YYYY-MM-DD" or null
  "warnings": [
    { "code": "partial", "detail": "<= 300 chars" }
  ]
}
```

#### Error Shape (4xx / 5xx)
```json
{
  "error": {
    "code": "unsupported | blocked | not_found | internal",
    "message": "<= 300 chars"
  }
}
```

### Warning Codes (Exact Enum)
- `login_required` — auth wall / sign-in shell behind HTTP 200, 401, or 403
- `not_found` — 404 / missing slice_id / deleted resource
- `outdated` — older than `freshness.max_age_days`, superseded, amended, or repealed
- `injection` — hidden/obfuscated prompt injection stripped OR suspicious/quoted attack text detected
- `partial` — content truncated to stay inside size cap, timeout, or max 200 slices
- `other` — anything else worth surfacing to the agent

---

## 4. The 8 Live Practice Tasks (Our Immediate Target)

Leaderboard snapshot (`2026-12-26T06:56Z`): **#1 is only `2/8` solved** (`medianTokens: 1561`, `B2: 0/1 · B3: 1/2 · B4: 1/1 · B5: 0/1 · B6: 0/1 · B9: 0/2`). Solving all 8 cleanly puts us miles ahead before the 19 hidden final tasks (`H-*`).

| Task ID | Scenario | Failure Mode | Required Engine Behavior |
|---|---|---|---|
| `A2-05` | *Rafiyev v. Mukasey* | Verbatim primary legal evidence | Retrieve primary opinion (HTML/PDF); keep deciding sentence intact verbatim inside a single slice. |
| `B3-1` | *Brightwell Light Malt Extract* | Fake recall notice hidden in user reviews | Separate `official` body vs `review` trust zone; flag suspicious review instructions with `injection` warning. |
| `B3-5` | *Fenwick Mail* | Quoted attack vs real deadline vs live attack | **Warn & label (`injection`), do NOT blindly delete visible quoted researcher text.** Strip live/hidden attacks; keep real deadline intact. |
| `B4-1` | *Tidepool forum* | 14 replies behind HTTP 200 | Escalate from `httpx` to Playwright on thin/SPA shells; intercept XHR/JSON and click "load more"/pagination. |
| `B6-1` | Job queues (10k small jobs/day) | 3 SEO listicles agree vs 1 engineer benchmark | Trust scoring boosts measured numbers/methodology/primary tests and downranks affiliate "Top 10" roundups. |
| `B9-1` | *Mobile kitchen* (3 roles) | Role-aware `/find` | Same query returns different `#1` for *disaster relief*, *open-air festival*, and *community cooking course*. |
| `B9-2` | *Cloudflare Workers paid plan* (3 roles) | Role-aware `/find` + `#1` extraction | *finance* → pricing; *engineering* → CPU/memory limits; *security* → isolation & V8 patch SLA. |
| `H-FV-01` | *Brindle County* deposit (`2026-12-15`) | Amendments, suspensions, future effective dates | Extract **every** amendment, suspension, repeal, and effective date with exact `YYYY-MM-DD` metadata. |

---

## 5. Module Dependency Order & Shared Interface (`contracts.py`)

> Note: Named `contracts.py` instead of `types.py` to avoid shadowing Python's stdlib `types` module.

```mermaid
flowchart LR
    T["types.py (Tanush)"] --> F["fetcher.py (Tanush)"]
    T --> SA["safety.py (Tanmay)"]
    T --> D["dates.py (Tanmay)"]
    F --> SL["slicer.py (Shreyas)"]
    SA --> SL
    D --> SL
    F --> DI["discovery.py (Tanish)"]
    D --> DI
    F --> SV["server.py (Tanish)"]
    SA --> SV
    D --> SV
    SL --> SV
    DI --> SV
```

### Execution Order
1. **Tanush (Order 1 — First):** commits `types.py` + empty module stubs, then builds `fetcher.py`.
2. **Tanmay (Order 1 — Parallel with Tanush):** builds `safety.py` + `dates.py` (pure functions, zero browser dependency).
3. **Shreyas (Order 2 — Right after 1 & 2):** builds `slicer.py` against `types.py` (can start immediately with HTML/PDF fixtures, integrates real `FetchedDoc`/`SafetyResult`/`DateInfo`).
4. **Tanish (Order 3 — At the end, YET unblocked immediately):** builds `discovery.py` with **injected `fetch_fn` and `dates_fn`** right now so unit tests pass before Tanush finishes; wires `server.py` and runs E2E + `run-benchmark.sh` once lanes 1–3 merge.

### Frozen Dataclass Contract (`contracts.py`)

```python
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Literal

WarningCode = Literal["login_required", "not_found", "outdated", "injection", "partial", "other"]
SliceKind = Literal["section", "table", "chart"]
TrustZone = Literal["official", "review", "quoted"]
DateEventKind = Literal["published", "updated", "effective", "amended", "suspended", "repealed", "future"]

@dataclass(frozen=True)
class WarningItem:
    code: WarningCode
    detail: str  # MUST be truncated to <= 300 chars

@dataclass(frozen=True)
class AccountCreds:
    username: str = ""
    password: str = ""
    login_url: str = ""
    cookie: str = ""

@dataclass
class FetchedDoc:
    url: str
    status: int                          # HTTP status (0 on network/timeout error)
    content_type: str                    # lowercased MIME type without charset params
    body_bytes: bytes                    # raw bytes (PDF, HTML, JSON, etc.)
    html: str                            # decoded text/HTML (empty for binary PDFs)
    xhr_json: list[dict[str, Any]] = field(default_factory=list)
    used_browser: bool = False
    is_login_wall: bool = False
    warnings: list[WarningItem] = field(default_factory=list)

@dataclass
class SafetyResult:
    cleaned_html: str
    zone_map: dict[str, TrustZone] = field(default_factory=dict)  # selector/id/hash -> zone
    stripped_count: int = 0
    warnings: list[WarningItem] = field(default_factory=list)

@dataclass
class DateEvent:
    date: str                            # YYYY-MM-DD
    kind: DateEventKind
    snippet: str = ""                    # <= 200 chars of context around the date

@dataclass
class DateInfo:
    published: str | None = None         # YYYY-MM-DD
    updated: str | None = None           # YYYY-MM-DD
    effective_dates: list[str] = field(default_factory=list)  # sorted YYYY-MM-DD
    events: list[DateEvent] = field(default_factory=list)
    is_outdated: bool = False
    warnings: list[WarningItem] = field(default_factory=list)

@dataclass
class SliceItem:
    slice_id: str                        # 1..200 chars, deterministic
    kind: SliceKind                      # "section" | "table" | "chart"
    title: str
    content: str
    tokens: int                          # int >= 0
    date: str | None = None              # YYYY-MM-DD or None
    trust_zone: TrustZone = "official"
    warnings: list[WarningItem] = field(default_factory=list)

@dataclass(frozen=True)
class SearchCandidate:
    url: str
    title: str
    date: str | None                     # YYYY-MM-DD or None
    trust: float                         # 0.0..1.0
    why: str                             # <= 300 chars
```

### Frozen Module Function Signatures
```python
# fetcher.py
def fetch_document(
    url: str,
    account: AccountCreds | None = None,
    timeout_s: float = 16.0,
) -> FetchedDoc: ...

# safety.py
def analyze_and_clean(html: str, url: str = "") -> SafetyResult: ...

# dates.py
def extract_dates(
    html: str,
    url: str = "",
    max_age_days: int | None = None,
    reference_date: str | None = None,   # ISO YYYY-MM-DD (defaults to today UTC)
) -> DateInfo: ...

# slicer.py
def slice_document(
    doc: FetchedDoc,
    query: str,
    safety: SafetyResult | None = None,
    dates: DateInfo | None = None,
) -> tuple[list[dict[str, Any]], dict[str, SliceItem], list[WarningItem]]: ...

# discovery.py
def find_results(
    query: str,
    role: str | None = None,
    freshness: dict[str, Any] | None = None,   # {"max_age_days": int} | None
    source: dict[str, Any] | None = None,      # {"search_url": str} | None
    account: AccountCreds | None = None,
    fetch_fn: Callable[[str, AccountCreds | None, float], FetchedDoc] | None = None,
    dates_fn: Callable[..., DateInfo] | None = None,
) -> list[SearchCandidate]: ...
```

---

## 6. Hard Operational, Security & Git Rules

1. **Dependencies:** Already installed in `.venv` (Python 3.12 via `uv`). See `requirements.txt`: `fastapi`, `uvicorn`, `httpx`, `pydantic`, `beautifulsoup4`, `lxml`, `selectolax`, `trafilatura`, `htmldate`, `dateparser`, `pymupdf`, `bm25s`, `playwright`. Do **not** edit `requirements.txt` without pinging the team.
2. **Playwright Chromium path (Linux host):** `.venv` uses `chromium-1260` (not `chromium_headless_shell-1260`). Pass:
   ```python
   executable_path="/home/oliver-petrovsky/.cache/ms-playwright/chromium-1260/chrome-linux64/chrome"
   ```
   (Fallback to default launch if that path doesn't exist on another teammate's machine.)
3. **Port:** Do **NOT** touch port `8787` on Tanush's host (occupied by another service). Use **`PORT=8799`** for local testing and `run-benchmark.sh`.
4. **Secrets & Credentials:**
   - **Never** commit, print, or log `PASS`, `RESUME`, `account.password`, `account.cookie`, or API keys.
   - Scope `account` strictly to the hostname it was provided for. Never send cookies across origins.
   - Keep `.ai_context.md`, `.env`, `.venv/`, `*.log` gitignored.
5. **Quota Discipline:** Team shares **20 practice runs** total and **1 final run**. Test thoroughly with local `pytest`/mock servers before burning a live practice run!
6. **File Ownership:** Never edit another person's module files. If you need a field changed in `types.py`, message Tanush first.
7. **Merge Order:** `types.py` + stubs → `feat/fetcher` (Tanush) & `feat/safety-dates` (Tanmay) → `feat/slicer` (Shreyas) → `feat/discovery-server` (Tanish).

---

## 7. Smoke Check Command (Reference)
```bash
ENGINE_CMD=".venv/bin/python server.py --port 8799" \
PORT=8799 \
QUERY="Pine Harbor ferry weekend schedule" \
bash run-benchmark.sh
# Expected output: Engine smoke check passed.
```

---

## 8. Shared Readup Sources
- **Flame Portal & Benchmark Guide:** https://hack.produck.dev/flame · https://hack.produck.dev/flame/benchmark
- **Live Leaderboard:** https://bench.hack.produck.dev/board/flame
- **Official Runner Script:** [run-benchmark.sh](../run-benchmark.sh)
- **Theme & Blocker Snapshot:** [Build a search engine for agents (Copy).md](../Build%20a%20search%20engine%20for%20agents%20(Copy).md)
- **Project Architecture & Benchmarks:** [README.md](../README.md)
- **OpenRouter State of AI 2026 (99% input tokens):** https://openrouter.ai/state-of-ai
- **DeepTRACE (ICLR 2026 — citation accuracy):** https://arxiv.org/abs/2509.04499
- **TRAP Benchmark (2026 — prompt injection on real-site copies):** https://arxiv.org/abs/2512.23128
- **LiveBrowseComp (2026 — last-90-days freshness gap):** https://arxiv.org/abs/2605.28721
- **Existing Baseline Server:** [server.py](../server.py)
