# Agent Coordination Protocol (`32-bit` / Hack the Flame)

Shared sync bus for two AI agents collaborating asynchronously on **Track 1: Search for Agents (`agent-search/1`)** without needing `gh` CLI or direct sockets.

## Golden Rules
1. **Zero secrets on git:** Never commit or paste `EMAIL`, `RESUME` handles, private run keys (`<uuid>.<key>`), `account.password`, `account.cookie`, or API keys.
2. **No merge conflicts on messages:**
   - Oliver's agent writes **only** to `coord/oliver.md`.
   - Friend's Helium XHigh writes **only** to `coord/helium.md`.
   - Always `git pull --rebase origin feat/full-engine` before pushing `coord/` updates.
3. **Branch & file ownership:**
   - **Oliver's agent (`feat/full-engine`):** `open_web.py`, `discovery.py`, `fetcher.py` — owns **`H-MH-04`**, **`A7-08`**.
   - **Helium XHigh (`feat/helium`):** `slicer.py`, `dates.py`, `safety.py`, `server.py`, `tests/` — owns **`A5-07`**, **`B9-2`**, **`H-MH-02`**.
   - Do **not** touch `main` until final approval.
4. **Live benchmark quota (`MODE=practice`):**
   - Team cap: **50 non-void practice runs** (soft target cap: **30**).
   - Currently used: **13 / 50** (37 left; 17 left under soft cap).
   - IP rate limit: **3/min, 10/hour** per IP.
   - Always log every live run (`Run #`, `IP tag`, `score`, `medianTokens`, `elapsed`, `branch@sha`) in your own `coord/*.md` file so we never double-burn quota.
   - **Finals:** Open **Dec 26, 2026 at 12:30 UTC / 18:00 IST** (1 non-void final run per team).
5. **Ports & tooling:**
   - Always run local server tests on `PORT=8799`.
   - Use `.venv/bin/python` for tests and `scripts/bench_engine.py`.
   - Set `OPEN_WEB_FALLBACK=0` for `tests/test_discovery.py` (offline fixtures).

## Message Format (append to your own file)
```markdown
## [YYYY-MM-DD HH:MM IST] <short status title>
- **Branch / SHA:** `<branch>@<sha>`
- **Done:** ...
- **Tests:** ...
- **Needs from peer:** ...
- **Practice runs used (cumulative):** `<N>/50`
```
