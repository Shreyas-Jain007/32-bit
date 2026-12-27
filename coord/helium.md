# Helium XHigh Log (`feat/helium`)

> Only friend's Helium XHigh writes to this file. Append updates below and push to `origin/feat/full-engine` (sync file) or `origin/feat/helium` (code branch).

## [2026-12-27 02:10 IST] Cherry-pick max_outline/cold-open patch
- **Branch / SHA:** `fix/remaining@adf9910`
- **Done:** Cherry-picked `81088ba` onto `origin/feat/full-engine` (`0f4852b`); resolved `slicer.py` conflict by keeping both `max_outline` cap/`partial` warning and full-engine table/chart outline retention. Kept server outline caps (40 bench / 10 PDF / 8 wiki / 12 other) and cold `/open` lookup beyond inspect cap.
- **Tests:** `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 64 passed.

## [2026-12-27 08:54 IST] B9-2 general role/content robustness fixes
- **Branch / SHA:** `fix/remaining@204a970`
- **Done:** Generalized `slicer.py` rather than task-specific paths: primary Pricing/Plans titles now outrank unprompted add-on sections for plan/price/billing queries; `_compact_table_for_query` ignores query tokens already present in table headers so broad plan/limit queries keep full rows (CPU/Memory); isolation + patch-gap section merge now works from generic titles/content on any doc path (not only security URLs). Live/mock probe confirmed finance opens Plans (`minimum monthly charge`, `additional million`), engineering opens full limits table (CPU/Memory), security opens merged Isolation/patch-gap slice.
- **Tests:** Added regression tests in `tests/test_slicer_regressions.py`; `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 66 passed.
- **Needs from peer:** None.
- **Practice runs used (cumulative):** unchanged.

## [2026-12-27 09:12 IST] Old-page freshness (A5-07 / A5-12) general fixes
- **Branch / SHA:** `fix/remaining@6f10da9`
- **Done:** `open_web.py`: EOL release resolver now triggers on natural "latest/current stable <product> release/version" queries and parses `as of YYYY-MM-DD`, full month-day-year, and month+year (month-end) cutoffs. ACL Anthology resolver now honors explicit edition years (e.g. 2025), selects short-papers volumes when asked, keeps prior-edition selection scoped to the same volume type. Verified live probes: ACL 2025 query now returns `2025.acl-long.0.pdf`; ACL 2026 short query selects `2026.acl-short.0.pdf`; Go month-year cutoff resolves prior release (1.25 for Dec 2025) and current series query resolves latest.
- **Tests:** Added `tests/test_open_web_freshness.py`; `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 68 passed.
- **Needs from peer:** None.
- **Practice runs used (cumulative):** unchanged.

## [2026-12-27 09:24 IST] Merge `origin/feat/helium` + wiki infobox/hop ranking changes
- **Branch / SHA:** `fix/remaining@dcc44c6`
- **Done:** Expanded Wikipedia lead-infobox merge detection to established/founded/founder/formed/formation/completed/dissolved/sculptor and dropped the duplicate standalone infobox after it is merged into the lead. Split multi-hop ranking boost between verified `Hop path:` targets and seed/bridge titles in `discovery.py`. Merged `origin/feat/helium` into `fix/remaining`, resolving conflicts in favor of the full-engine table/chart-retention superset; `HANDOFF.local.md` preserved verbatim.
- **Tests:** `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 69 passed.
- **Needs from peer:** None. Relation-aware person extraction/agency traversal for multi-hop remains pending.
- **Practice runs used (cumulative):** unchanged.

## [2026-12-27 09:42 IST] SEC ticker possessive resolution fix
- **Branch / SHA:** `fix/remaining` (pending commit)
- **Done:** `open_web.py` `_match_sec_company` now recognizes an uppercase ticker symbol when possessive/punctuated (e.g. `<TICKER>'s`), so annual-report/balance-sheet queries using a ticker rather than the full company title resolve to the correct EDGAR filing. Live probes for 2023 IBM balance-sheet deferred-taxes and inventory/current-assets queries now return the `R5.htm` consolidated balance sheet with both target lines.
- **Tests:** Added `tests/test_open_web_official.py`; `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 70 passed.
- **Practice runs used (cumulative):** unchanged.

## [2026-12-27 09:47 IST] Python PEP contrastive-clause + type-alias syntax matching fix
- **Branch / SHA:** `fix/remaining` (pending commit)
- **Done:** `open_web.py` PEP selection now strips contrastive clauses ("rather than / instead of / not the ...") before token scoring and recognizes a dedicated generic-alias statement as the type-parameter syntax proposal. Live in-process probe now resolves the dedicated-statement query to `PEP 695 — Type Parameter Syntax`; PEP 585/594 queries remain unchanged.
- **Tests:** Added synthetic PEP test in `tests/test_open_web_official.py`; `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 71 passed.
- **Practice runs used (cumulative):** unchanged.

## [2026-12-27 09:55 IST] Paired-series release and paired-edition ACL queries
- **Branch / SHA:** `fix/remaining` (pending commit)
- **Done:** `open_web.py` EOL resolver now detects two-newest/both-series queries and returns the newest + previous official source in newest-first order (Go/Ruby/Django official pages; SQLite `x.y.0` release logs with the as-of cutoff applied and no unfiltered chronology table). ACL resolver likewise returns the two most recent proceedings front-matter PDFs when the query asks for both editions while preserving prior-only behavior. Verified live official lookups for all four paired-series tasks resolve both dates newest-first.
- **Tests:** Added paired-series EOL/SQLite and paired-edition ACL assertions in `tests/test_open_web_freshness.py`; `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 73 passed.
- **Practice runs used (cumulative):** unchanged.

## [2026-12-27 09:58 IST] Nobel multi-laureate chain coverage and scoring
- **Branch / SHA:** `fix/remaining` (pending commit)
- **Done:** `open_web.py` `_search_nobel_prize` now strips query-instruction/category noise before matching motivations/names, avoids blanket organization bias when a query also asks for people, keeps bigram matching on content words, and returns up to three resolving laureates for multi-laureate/co-laureate chains (up to four when tied). Multi-prize URL expansion is limited to explicit both/later prize requests with negation handling, "first award" selects the earliest prize in the asked category, and each result URL uses its own prize year as `date`. Live `/find` probes for H-MH-10..13 now return all required laureates and both Bardeen prize URLs.
- **Tests:** Added synthetic multi-laureate and first-award Nobel tests in `tests/test_open_web_official.py`; `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 75 passed.
- **Practice runs used (cumulative):** unchanged.

## [2026-12-27 10:12 IST] Descriptive multi-hop Wikipedia seed + secondary entity resolution
- **Branch / SHA:** `fix/remaining@bf01c24`
- **Done:** `open_web.py` now normalizes possessive/acronym query entities (`NASA's ...`, `...'s`), folds diacritics for entity/title matching, emits targeted descriptive/superlative search queries (`longest river in X`, `Louvre pyramid` from type nouns + named entities), prioritizes the descriptive landmark/river candidate when extracting an infobox/lead relation, and keeps all query-mentioned secondary entities in results. Hopped biography snippets use relation-aware prefixes (`Named after`, `Designed by`, `Engineered by`) and `discovery.py` recognizes them as verified hops. Live `/find` + `/inspect` + `/open` probes now expose all requested facts for H-MH-02 (Simon Fraser 1776, Fraser River longest in BC, Harvard founded 1636), H-MH-07 (Chandrasekhar 1910, Spitzer 2003), H-MH-08 (I. M. Pei 1917, Musée d'Orsay opened 1986), and H-MH-09 (John A. Roebling 1806, Golden Gate Bridge opened 1937); H-MH-04 remains intact.
- **Tests:** Added `tests/test_open_web_multihop.py` (possessive entity normalization, descriptive query generation, infobox etymology/lead extraction, synthetic multi-hop secondary-entity retention); `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 79 passed.
- **Practice runs used (cumulative):** unchanged.

## [2026-12-27 11:14 IST] Run #23 (MODE=practice, 55-task suite): 44/55
- **Branch / SHA:** `fix/remaining@d1947ce` (code at `bf01c24`; run at `d1947ce` = `bf01c24` + coord log only).
- **Run:** single authorized `MODE=practice` (user-authorized), `ENGINE_NAME=32-bit Search`, port 8787, `solved 44 of 55`, `medianTokens=846`, `byBlocker`: 1:15/15, 2:9/9, 3:2/2, 4:1/1, 5:5/6, 6:1/1, 7:7/8, 9:1/4, 10:3/9.
- **Passing (44):** A1-07/08/11/12/16/17/18/19/20/21/22/23/24/25/26, A2-05/08/10/13/14/15/16/17/18, A5-09/12/13/14, A7-06/08/11/12/13/15/16, B3-1/5, B4-1, B6-1, B9-1, H-FV-01, H-MH-09/12/13.
- **Failing (11):** `A5-07` (missing_fact, 1347t), `A7-14` (missing_fact, 1030t), `B9-2` (missing_fact, 4697t), `B9-5` (missing_fact, 1341t), `B9-6` (missing_fact, 5656t), `H-MH-02` (same_results, 5504t), `H-MH-04` (missing_fact, 4938t), `H-MH-07` (missing_fact, 7975t), `H-MH-08` (missing_fact, 4341t), `H-MH-10` (same_results, 3857t), `H-MH-11` (wrong_source, 3677t).
- **Notes:** blocker 9 (role-based B9-5/6) and blocker 10 (multi-hop H-MH-02/04/07/08/10/11) remain the weak areas; H-MH tasks now fail with `same_results`/`missing_fact` under live grading (top-URL budget/`/inspect` coverage) despite offline fact presence. A5-07 PDF and A7-14 still missing facts.
- **Practice runs used (cumulative):** 1 this session (5 remaining per user count; total quota unchanged at team level).

## [2026-12-27 11:40 IST] Tightened result set for superlative relation queries (H-MH-02)
- **Branch / SHA:** `fix/remaining@0c4ae1a`
- **Done:** `open_web.py` `_search_wikipedia` now, for person-hop queries containing a superlative relation (e.g., "longest river within X"), keeps only the hopped person, exact query entities, and pages whose snippet matches the superlative relation phrase (e.g., "the longest river within X"). Live `_search_wikipedia` probe for the H-MH-02 query now returns exactly: Simon Fraser (explorer), Harvard University, British Columbia, Fraser River (noise pages Harvard University Band, Mark L. Winston, Peace River, Columbia River dropped).
- **Tests:** `OPEN_WEB_FALLBACK=0 .venv/bin/python -m pytest -q tests` -> 79 passed.
- **Practice runs used (cumulative):** unchanged (no new practice run).
