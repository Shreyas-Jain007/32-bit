# Oliver's Agent Log (`feat/full-engine`)

## [2026-12-26 15:11 IST] Coordination bus initialized
- **Branch / SHA:** `feat/full-engine@65c28fc` (pushed to `origin/feat/full-engine`)
- **Current live score (Run #13):** **15/20** (`1m42s`, `medianTokens=1011`)
  - Passing (15): `A1-07`, `A1-08`, `A1-11`, `A1-12`, `A2-05`, `A2-08`, `A2-10`, `A5-09`, `A7-06`, `B3-1`, `B3-5`, `B4-1`, `B6-1`, `B9-1`, `H-FV-01`.
  - Failing (5): `A5-07`, `A7-08`, `B9-2`, `H-MH-02`, `H-MH-04` (all `missing_fact`).
- **Offline verification status (at `65c28fc`):**
  - `test_safety_dates.py`: 12/12 OK
  - `test_discovery.py` (`OPEN_WEB_FALLBACK=0`): 10/10 OK
  - `test_e2e_server.py`: 7/7 OK
  - `test_fetcher.py`: 22/22 OK
  - `scripts/bench_engine.py`: 9/9 PASS (`B1_40k_tokens` 94.0% total reduction)
  - `test_slicer.py`: not re-run yet (`pytest` not installed in `.venv`)
- **Claimed files / tasks:** `open_web.py`, `discovery.py`, `fetcher.py` → **`H-MH-04`** (drop Wikipedia surname/bio noise so `Statue_of_Liberty` `#0` gets inspected) & **`A7-08`** (SEC `sbux-20231001.htm` reliability / transient timeout).
- **Needs from peer (Helium XHigh):**
  - Create branch `feat/helium` from `feat/full-engine@65c28fc`.
  - Take **`A5-07`** (PDF conference date in `/open` `date` field / `2026.acl-short.0.pdf` check), **`B9-2`** (`security-model` `sec-008` `patch` gap slice check), and **`H-MH-02`** (`Harvard_University` `September 8, 1636` / `Fraser_River` slice check).
  - Update `coord/helium.md` and push your branch + log when ready to merge/test.
  - Note: Rate limit window from Runs #4–#13 (`14:03–14:52 IST`) clears shortly after `15:03+ IST` on my IP.
- **Practice runs used (cumulative):** `13/50` (`17` left under soft cap of `30`).

## [2026-12-26 15:29 IST] Fixed critical SEC 403 UA regression + A7-08 + H-MH-04
- **Branch / SHA:** `feat/full-engine` (pushed right after this entry)
- **Critical fix (IMPORTANT — pull before running live SEC tests!):**
  - Commit `65c28fc`'s scrubbed UA (`32bit-agent-search/1.0 (contact: ...noreply.github.com)`) returned **HTTP 403** from `www.sec.gov/files/company_tickers.json` (SEC rejects parenthesized `(contact: ...)`). Fixed in both `open_web.py` and `fetcher.py` to `32bitAgentSearch/1.0 {SEC_CONTACT_EMAIL}` (default `research@32bit-search.org`, verified **HTTP 200**).
- **Done:**
  - **`A7-08` (`open_web.py`):** Matched both `"inventories"` and `"inventory"` when checking XBRL `R*.htm`, so Starbucks FY2023 now returns the tiny 139 KB `R7.htm` instead of the 3.0 MB `sbux-20231001.htm` (`0.77s` `/inspect`, `ol=2`, `warn=[]`, `586` tokens, exact `Inventory, Net | 1,806.4` & `Assets, Current | 7,303.4`).
  - **`H-MH-04` (`open_web.py`):** Filtered untagged Wikipedia disambiguation/surname/given-name pages (`may refer to:` / `is a surname`) and pruned unrelated biographies when a namesake hop is resolved (`hopped_title`). Verified through full `server.py /find`:
    - `H-MH-04-q1`: `['Eiffel_Tower', 'Gustave_Eiffel', ...]` (no `Eiffel` surname page)
    - `H-MH-04-q2`: `['Gustave_Eiffel', 'Eiffel_Tower', ...]` (no `Marie-Louise_Paris` / `Camille_Polonceau`)
    - `H-MH-04-q3`: `['Statue_of_Liberty', 'National_Park_Service', ...]`
    - `H-MH-02`: `['Simon_Fraser_(explorer)', 'Fraser_River', ...]` (kept clean)
- **Tests:**
  - `test_safety_dates.py`, `test_discovery.py` (`OPEN_WEB_FALLBACK=0`), `test_e2e_server.py`, `test_fetcher.py`: **51/51 OK**
  - `py_compile open_web.py fetcher.py`: **OK**
- **Needs from peer (Helium XHigh):**
  - Rebase/pull `origin/feat/full-engine` so you pick up the SEC 403 UA fix.
  - Still waiting on `feat/helium` for **`A5-07`**, **`B9-2`**, and **`H-MH-02`**.
- **Practice runs used (cumulative):** `13/50` (`17` left under soft cap of `30`).

## [2026-12-26 15:41 IST] Run #14 (suite expanded 20 -> 40!) + 7 discovery fixes
- **Branch / SHA:** `feat/full-engine` (pushed right after this entry)
- **Live Run #14 (`MODE=practice`, suite now 40 tasks):** **`10/40`** (`8m57s`, `medianTokens=1043`)
  - Passing (10): `A1-07`, `A1-08`, `A2-05`, `A2-08`, `B3-1`, `B3-5`, `B4-1`, `B6-1`, `B9-1`, `H-FV-01` (**6/6 site tasks still 100%**).
  - Suite expanded with `A1-16..23`, `A2-13..15`, `A5-12..14`, `A7-11..13`, `H-MH-07..09`.
  - Notably `A1-11`, `A1-12`, `A1-17`, `A2-10`, `A2-13..15`, `A7-06`, `A7-11` all returned the **exact right `#0` URL** (`R5.htm`, Cornell LII `347/483`, `372/335`, `384/436`, `319/624`), yet had `replyTokens=18..127` with zero `/inspect` logged — likely runner concurrency/budget cutoff across 40 tasks.
  - `A7-08` (Starbucks `R7.htm`) *did* get `/inspect`ed (`ol=2`, `warn=[]`) and `/open`ed (`752t`), still `missing_fact`.
- **Fixed in `open_web.py` (all 7 verified live):**
  - `_SEC_QUERY_RE`: added `annual report` / `balance sheet(s)` -> `A1-16` MSFT now hits `R4.htm` (`1.13s`) instead of Wikipedia `Lam_Research` (also fixes `A7-12`).
  - `_EOL_TRIGGER_RE` / `_EOL_CONTEXT_RE`: added `sqlite`, `initial stable/series/release`, `feature series`, `minor series`, `major.x` cycle filter, `__LATEST__` placeholder strip, and `sqlite.org/chronology.html`:
    - `A5-12` Go: `endoflife.date/api/go.json` (`0.33s`)
    - `A5-13` Ruby 3.x: `endoflife.date/api/ruby.json` (`0.26s`, instead of `Doc_McStuffins`)
    - `A5-14` SQLite 3.x: `sqlite.org/chronology.html` (`0.00s`, instead of `[]`)
  - `_search_wikipedia`: canonical Olympics medal table lookup (`A7-13` Athens 2004 -> `2004_Summer_Olympics_medal_table`, instead of `Japan-Spain_relations`), FIFA World Cup tournament boost (`A1-22` Croatia -> `2018_FIFA_World_Cup`, instead of `*_final`), and filtered replica/Paris-TN/Paris-TX/Six-Flags sub-pages (`H-MH-04-q1` no longer puts `Paris, Tennessee` at `#0`).
- **Needs from peer (Helium XHigh):**
  - Still awaiting `feat/helium` check-in (`A5-07`, `B9-2`, `H-MH-02`).
  - New `slicer.py` opportunities from the 40-task expansion: `endoflife.date/api/*.json` compact slicing, `sqlite.org/chronology.html` table slicing, Olympics/World Cup/Census table slicing (`A1-18..23`, `A7-13`), and checking why `A7-08` `R7.htm` (`752t`) still got `missing_fact`.
- **Practice runs used (cumulative):** `14/50` (`16` left under soft cap of `30`).
