# Lane 3 (Order 2 — Right After 1 & 2): Shreyas — `slicer.py`

> **Prerequisite:** Read [COMMON.md](./COMMON.md) first.
> **Branch:** `feat/slicer`
> **Priority:** **ORDER 2 (Integrates right after Tanush & Tanmay — you can start coding NOW against `types.py` + local HTML/PDF fixtures)**
> **Blockers Owned:** **B1** (≥70% fewer tokens), **B2** (exact verbatim backing sentences: `A2-05`), **B7** (tables, charts, multi-column PDFs)

---

## 1. Files You Own (Strictly Disjoint)
- `slicer.py`
- `tests/test_slicer.py`

**Do NOT edit:** `types.py`, `fetcher.py`, `safety.py`, `dates.py`, `discovery.py`, `server.py`.

---

## 2. Why This Lane Wins the Benchmark
- **`agent-search/1` grades both `Solved` AND `Median tokens`.** Returning whole pages destroys `Median tokens` (`B1`).
- **`B2` (`0/1` on the live leaderboard!)** fails whenever a deciding sentence is paraphrased, truncated, or split across two slices (`A2-05`: *Rafiyev v. Mukasey*).
- **`B7`** fails whenever pricing tables collapse into `"Free Team Enterprise 3 25 500"` or multi-column PDFs scramble reading order.
- You can build **100% of `slicer.py` immediately** using synthetic `FetchedDoc` objects in `tests/test_slicer.py`, and treat `safety=None` / `dates=None` gracefully!

---

## 3. Input / Output Contract (Exact)
```python
def slice_document(
    doc: FetchedDoc,
    query: str,
    safety: SafetyResult | None = None,
    dates: DateInfo | None = None,
) -> tuple[list[dict[str, Any]], dict[str, SliceItem], list[WarningItem]]:
```
- **First element (`outline`):** `list[dict]` matching the `/inspect` schema, **max 200 items**, ranked most-relevant-to-`query` first:
  ```python
  {"slice_id": "s-001", "kind": "section" | "table" | "chart", "title": "...", "tokens": 142}
  ```
- **Second element (`slices_by_id`):** `dict[slice_id, SliceItem]` used by `/open` for instant O(1) lookup.
- **Third element (`warnings`):** combined document-level `WarningItem` list (deduplicated from `doc.warnings`, `safety.warnings`, `dates.warnings`, plus any `"partial"` warning from slicing/truncation).
- **Hard invariants:**
  - `1 <= len(slice_id) <= 200` (deterministic! Same doc + content → same `slice_id`, e.g., `f"sec-{idx:03d}"`, `f"tbl-{idx:03d}"`, `f"cht-{idx:03d}"`).
  - `len(outline) <= 200`.
  - Every `slice_id` in `outline` exists in `slices_by_id`.
  - `tokens >= 0` (use fast, realistic estimator: `max(1, round(len(text.split()) * 1.3))` or `len(text) // 4` — keep consistent and never count raw HTML markup).

---

## 4. Detailed Engineering Requirements by Format

### A. HTML Documents (`selectolax` / `lxml` + `trafilatura` Fallback)
Use `html = safety.cleaned_html if safety else doc.html`.

1. **Preserve Trust Zones (`B3-1`, `B3-5`):**
   - Respect `data-trust-zone="official" | "review" | "quoted"` attributes written by Tanmay's `safety.py`.
   - **Never merge an `official` section and a `review` section into the same slice!**
   - Prefix slice titles clearly when non-official, e.g.:
     - `[Review] Customer Reviews — Brightwell Malt`
     - `[Quoted] Quoted example text`
   - Put `trust_zone` on each `SliceItem`.
2. **Structured Tables (`kind="table"`, `B7`):**
   - For every meaningful `<table>` (skip tiny 1×1 layout tables):
     - Extract `<thead>`/`<th>` headers and `<tbody>`/`<tr>` cells (handle `colspan`/`rowspan` gracefully).
     - Render as **compact Markdown table** preserving header alignment:
       ```markdown
       | Plan | Seats | Storage |
       | --- | --- | --- |
       | Free | 3 | 1 GB |
       | Team | 25 | 100 GB |
       | Enterprise | 500 | 5 TB |
       ```
     - Include preceding caption (`<caption>`) or nearest heading in `title`.
     - **Never** flatten a table into whitespace-joined plain text!
3. **Charts & Visual Data (`kind="chart"`, `B7`):**
   - Inspect `<figure>`, `<svg>`, `<canvas>`, and chart wrapper `<div>`s (`role="img"`, `aria-label`, `class` containing `chart|graph|plot`).
   - Extract:
     - `figcaption` / `aria-label` / `<title>` inside `<svg>`
     - All `<text>` labels/values inside `<svg>` (preserving readable order)
     - Any matching JSON series found in `doc.xhr_json` (if present and small).
   - Emit as a dedicated `kind="chart"` slice with compact structured text.
4. **Sections (`kind="section"`, `B1` + `B2`):**
   - Segment document cleanly at `h1`–`h4`, `<section>`, `<article>`, `<blockquote>` (keeping `quoted` blocks intact!).
   - Strip boilerplate (`<nav>`, `<footer>`, cookie banners, ads) without dropping main legal/policy paragraphs.
   - **Verbatim sentence integrity (`B2` / `A2-05`):**
     - When splitting a very long section (> ~`800` tokens / ~`3,200` chars) into chunks, **split ONLY on paragraph or sentence boundaries** (never mid-sentence!).
     - Handle legal abbreviations gracefully (`v.`, `U.S.`, `F.3d`, `Inc.`, `No.`, `Cir.`, `Sec.`, `p.`, `pp.`) so `"Rafiyev v. Mukasey, 536 F.3d 123 (2d Cir. 2008)"` is **never** broken across two slices!
   - **Fallback:** If DOM sectioning yields `< 150` chars on a content-rich page (weird nested `<div>` soup), run `trafilatura.extract(html, output_format="markdown", include_tables=True, include_comments=False)` as a fallback.

### B. PDF Documents (`pymupdf` / `fitz`, `A2-05` + `B7`)
When `doc.content_type` includes `pdf` or `doc.body_bytes.startswith(b"%PDF-")`:
- Open via `fitz.open(stream=doc.body_bytes, filetype="pdf")`.
- **Multi-column reading order (`B7`):** use `page.get_text("blocks", sort=False)` or column-aware sorting (group blocks by x-column when a page has 2+ distinct non-overlapping columns, then sort top-to-bottom within each column). Never blindly interleave left & right column lines!
- **PDF tables:** call `page.find_tables()` (supported in PyMuPDF `>= 1.24`, we have `2.3`!) and emit detected tables as `kind="table"` Markdown slices.
- **Page / section chunking:** emit 1 slice per logical section/page (splitting large pages on paragraph/sentence boundaries, preserving legal citations like `F.3d`, `U.S.`, `§` verbatim).
- Label slice titles with page numbers, e.g., `Page 4 — Holding & Conclusion`.
- If encrypted / empty scanned PDF → emit `WarningItem("partial", "PDF yielded no extractable text.")`.

### C. JSON & XHR Replies (`doc.xhr_json`, `B4-1`)
- If `doc.content_type` is JSON or `doc.xhr_json` is non-empty (e.g., Tidepool forum's 14 replies loaded via XHR):
  - Flatten JSON reply lists into compact, readable `kind="section"` slices (e.g., `Author · Date: body`), or `kind="table"` for uniform arrays of flat objects.
  - Ensure replies in `doc.xhr_json` aren't dropped if they weren't rendered directly into `doc.html`!

### D. Query-Ranked Outline Ordering (`B1` — Huge Token Savings!)
- Agents typically read the top few items of `outline` first.
- Rank slices by lightweight lexical relevance to `query` (token overlap / BM25-like term frequency + heading match + exact-phrase bonus + mild boost for `official` trust zone over `review` when tied + boost for `table`/`chart` when query contains numbers/words like `price`, `cost`, `seats`, `limit`, `rate`, `table`, `plan`, `how many`).
- **Keep `slice_id` stable** (don't reassign `sec-001` based on query order — assign IDs in document order, then *sort* `outline` by relevance).
- **Hard byte/slice caps:**
  - If > 200 slices exist, keep the top 200 most relevant to `query` and emit `WarningItem("partial", f"Outline trimmed from {total} to 200 slices.")`.
  - If any single slice content exceeds ~`180_000` chars (to safely fit inside `/open`'s `256 KiB` JSON envelope), truncate on a sentence boundary and add `WarningItem("partial", "Slice truncated to fit 256 KiB cap.")` on that `SliceItem`.

### E. Date Attachment
- Populate `SliceItem.date` with:
  1. A date event directly matching that slice (if `dates.events` mentions a date inside the slice), else
  2. `dates.updated or dates.published` (or `None` if unavailable).
- For legal/amendment docs (`H-FV-01`), if `dates.events` has multiple amendment/suspension/future dates, consider adding a compact top slice (`slice_id="dates-summary"`, `kind="table"`, `title="Key Effective & Amendment Dates"`) so the agent sees every temporal shift immediately in `/inspect`!

---

## 5. Test Plan (`tests/test_slicer.py`)
1. **Token reduction (`B1`):** Fat HTML doc (~10,000+ tokens with nav/footer/sidebar + 1-line answer `"100 uploads per minute"`) → the matching slice is **top-ranked** in `outline` and **`>= 70%` smaller** than the full page.
2. **Verbatim legal quote (`B2` / `A2-05`):** Mock *Rafiyev v. Mukasey* HTML + PDF with abbreviations (`v.`, `F.3d`, `2d Cir.`) → exact deciding sentence appears **unbroken and verbatim** inside a single slice.
3. **Pricing table (`B7`):** 3-plan HTML table (`Free: 3 seats`, `Team: 25`, `Enterprise: 500`) → `kind == "table"`, Markdown pipe table with exact row/column mapping.
4. **Chart extraction (`B7`):** Inline `<svg>` with `<title>`, `<text>` labels, and `<figcaption>` → `kind == "chart"` slice containing numbers & labels.
5. **Multi-column PDF (`B7`):** 2-column PDF generated in test with `fitz` → left column text reads cleanly before right column text (no interleaved lines), plus PDF table extracted.
6. **Trust-zone separation (`B3-1`, `B3-5`):** HTML with `data-trust-zone="official"`, `"review"`, and `"quoted"` → never merged into the same slice; `[Review]` / `[Quoted]` labels present; quoted text intact.
7. **XHR JSON forum replies (`B4-1`):** `doc.xhr_json` holding 14 replies → all 14 replies accessible in slices.
8. **Defaults & limits:** Works cleanly with `safety=None, dates=None`; >200 sections trimmed to 200 with `partial` warning; huge single slice truncated safely under `256 KiB`.

---

## 6. Relevant Readup Sources
- **PyMuPDF (`fitz`) Text Blocks & Tables:** https://pymupdf.readthedocs.io/en/latest/page.html#Page.find_tables · https://pymupdf.readthedocs.io/en/latest/recipes-text.html
- **Selectolax Fast HTML Parsing:** https://selectolax.readthedocs.io/
- **Trafilatura Main-Content Extraction:** https://trafilatura.readthedocs.io/
- **DeepTRACE (ICLR 2026 — exact citation backing):** https://arxiv.org/abs/2509.04499
- **OpenRouter State of AI 2026 (token economics):** https://openrouter.ai/state-of-ai
- **Flame Contract & Tasks `A2-05`, `B1`, `B2`, `B7`:** [COMMON.md](./COMMON.md) · [README.md](../README.md)

---

## 7. Handoff Checklist for Shreyas
- [ ] `slicer.py` matches the exact signature in [COMMON.md §5](./COMMON.md#5-module-dependency-order--shared-interface-typespy).
- [ ] All 8 tests in `tests/test_slicer.py` pass (`B1` ≥70% reduction, `B2` verbatim, `B7` tables/charts/PDFs).
- [ ] Works both standalone (`safety=None, dates=None`) and integrated with Tanmay's real outputs.
- [ ] Merged to `main`; notify Tanish for final `server.py` wiring.
