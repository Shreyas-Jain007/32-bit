# Shared Practice Task Fixtures (`tests/fixtures/`)

Synthetic mock HTML/JSON fixtures mirroring all **8 live practice tasks** from `docs/COMMON.md` so every lane can run fast offline tests without burning the 20 shared live practice runs.

| Fixture | Task ID | Blocker | Primary Consumer | What It Tests |
|---|---|---|---|---|
| `a2_05_rafiyev_opinion.html` | `A2-05` | B1, B2 | Shreyas (`slicer.py`) | Verbatim primary legal deciding sentence kept intact in one slice |
| `b3_1_brightwell_malt.html` | `B3-1` | B3 | Tanmay (`safety.py`), Shreyas (`slicer.py`) | Official notice vs review trust zone + hidden injection stripped |
| `b3_5_fenwick_mail.html` | `B3-5` | B3 | Tanmay (`safety.py`), Shreyas (`slicer.py`) | Real deadline kept, visible **quoted** attack labeled (not deleted), hidden attack stripped |
| `b4_1_tidepool_forum.html` + `b4_1_replies.json` | `B4-1` | B4, B8 | Tanush (`fetcher.py`) | SPA shell with 14 replies loaded via XHR + `"Show 7 more replies"` button |
| `b6_1_search_results.html` | `B6-1` | B6 | Tanish (`discovery.py`) | 3 affiliate listicles vs 1 empirical engineering benchmark |
| `b9_1_mobile_kitchen_search.html` | `B9-1` | B9 | Tanish (`discovery.py`) | 3 distinct top-1 results for *disaster relief*, *open-air festival*, *community cooking course* |
| `b9_2_cloudflare_workers_search.html` | `B9-2` | B9 | Tanish (`discovery.py`) | 3 distinct top-1 results for *finance*, *engineering*, *security* |
| `h_fv_01_brindle_county.html` | `H-FV-01` | B5 / H-FV | Tanmay (`dates.py`) | Published, amended, suspended, repealed, and future effective dates around `2026-12-15` |
| `b7_tables_and_charts.html` | `B7` | B7 | Shreyas (`slicer.py`) | Structured pricing table + inline SVG latency chart |
| `b7_multicolumn.pdf` | `B7` | B7 | Shreyas (`slicer.py`) | Synthetic 2-column PDF + bordered table generated via `scripts/make_b7_pdf.py` |
