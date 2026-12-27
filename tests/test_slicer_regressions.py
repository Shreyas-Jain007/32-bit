"""Regression tests for Option B outline capping, /open cache-miss lookup,
Wikipedia infobox lead selection, and PDF acceptance-rate slicing."""

from __future__ import annotations

import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server
from contracts import FetchedDoc
from slicer import MAX_SLICES, slice_document

CONTRACT = "agent-search/1"


def test_max_outline_default_and_explicit_cap() -> None:
    many_sections = "\n".join(
        f"<section><h2>Topic {i}</h2><p>Detail line for topic {i} in document.</p></section>"
        for i in range(215)
    )
    html = f"<html><body><main>{many_sections}</main></body></html>"
    doc = FetchedDoc(
        url="https://example.org/handbook",
        status=200,
        content_type="text/html",
        body_bytes=html.encode("utf-8"),
        html=html,
    )

    # Default preserves up to MAX_SLICES (200) and emits a partial warning.
    outline_default, slices_default, warns_default = slice_document(doc, "Topic 150")
    assert len(outline_default) == MAX_SLICES
    assert len(slices_default) == MAX_SLICES
    assert any(w.code == "partial" and "200" in w.detail for w in warns_default)

    # Explicit smaller cap trims output and still warns when total exceeded MAX_SLICES.
    outline_small, slices_small, warns_small = slice_document(doc, "Topic 150", max_outline=12)
    assert len(outline_small) == 12
    assert len(slices_small) == 12
    assert outline_small[0]["title"] == "Topic 150"
    assert any(w.code == "partial" and "215" in w.detail and "12" in w.detail for w in warns_small)

    # Explicit smaller cap on a normal <= 200-slice page trims silently (no noisy partial warning).
    modest_sections = "\n".join(
        f"<section><h2>Item {i}</h2><p>Content entry {i}.</p></section>"
        for i in range(20)
    )
    modest_html = f"<html><body><main>{modest_sections}</main></body></html>"
    modest_doc = FetchedDoc(
        url="https://example.org/items",
        status=200,
        content_type="text/html",
        body_bytes=modest_html.encode("utf-8"),
        html=modest_html,
    )
    o_mod, s_mod, w_mod = slice_document(modest_doc, "Item 17", max_outline=8)
    assert len(o_mod) == 8
    assert len(s_mod) == 8
    assert o_mod[0]["title"] == "Item 17"
    assert not any(w.code == "partial" for w in w_mod)


def test_open_cache_miss_finds_slice_beyond_inspect_cap() -> None:
    sections = "\n".join(
        f"<section><h2>Entry {i}</h2><p>"
        + (
            "Special needle fact for deep section verification."
            if i == 19
            else "Standard filler prose describing routine documentation details."
        )
        + "</p></section>"
        for i in range(22)
    )
    page_html = f"<html><head><title>Long Doc</title></head><body><main>{sections}</main></body></html>"

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            body = page_html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{port}/long-doc"
        client = TestClient(server.app)

        ri = client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": url, "query": "Special needle fact"},
        )
        assert ri.status_code == 200
        outline = ri.json()["outline"]
        assert len(outline) == 12
        needle_id = outline[0]["slice_id"]
        assert needle_id == "sec-020"

        # Simulate LRU cache eviction before /open.
        server._page_cache.clear()
        ro = client.post(
            "/open",
            json={"contract": CONTRACT, "url": url, "slice_id": needle_id},
        )
        assert ro.status_code == 200
        assert "Special needle fact" in ro.json()["content"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_wikipedia_infobox_skips_maintenance_banner_for_lead() -> None:
    html = """<!doctype html><html><head><title>Sample Explorer - Wikipedia</title></head><body>
    <main>
      <div>
        <p>Sample Explorer (1780-1855) was a navigator.</p>
        <p>For other people named Sample Explorer, see Sample Explorer (disambiguation).</p>
        <p>This article includes a list of general references but lacks sufficient corresponding inline citations. Please help improve this article by introducing more precise citations. (May 2026) (Learn how and when to remove this message)</p>
      </div>
      <table>
        <tr><th colspan="2">Sample Explorer</th></tr>
        <tr><th>Born</th><td>12 April 1780 Example Town</td></tr>
        <tr><th>Died</th><td>4 June 1855</td></tr>
      </table>
      <p>Sample Explorer (12 April 1780 - 4 June 1855) was a pioneer who mapped the northern coast and charted the Example River, which bears his name after his 1808 expedition across the ridge and inland basin.</p>
      <section><h2>Early life</h2><p>He grew up near the harbor before joining the overland survey company.</p></section>
    </main></body></html>"""
    doc = FetchedDoc(
        url="https://en.wikipedia.org/wiki/Sample_Explorer",
        status=200,
        content_type="text/html",
        body_bytes=html.encode("utf-8"),
        html=html,
    )
    outline, slices_by_id, _ = slice_document(doc, "birth year explorer river name", max_outline=8)
    merged = [
        sl for sl in slices_by_id.values()
        if "which bears his name" in sl.content and "12 April 1780 Example Town" in sl.content
    ]
    assert merged, f"Expected infobox merged onto real lead; got {[(s.slice_id, s.content[:90]) for s in slices_by_id.values()]}"
    assert outline[0]["slice_id"] == merged[0].slice_id


def test_plan_pricing_section_outranks_addon_and_limits_table_keeps_query_dimension_rows() -> None:
    pricing_html = """<!doctype html><html><head><title>Functions Pricing</title></head><body><main>
      <h1>Functions paid plan pricing</h1>
      <section><h2>Overview</h2><p>Functions offers free and paid plans for production workloads with predictable billing across requests.</p></section>
      <section><h2>Plans</h2><p>The paid plan has a minimum monthly charge of $7 per account. Included usage is 12 million requests per month; additional usage costs $0.42 per additional million requests.</p></section>
      <section><h2>Compute</h2><p>Compute is billed at $0.03 per additional million CPU milliseconds.</p></section>
      <section><h2>Add-ons</h2><p>Vector storage add-on pricing is $0.02 per million queried dimensions.</p></section>
    </main></body></html>"""
    pricing_doc = FetchedDoc(
        url="https://example.org/functions/pricing",
        status=200,
        content_type="text/html",
        body_bytes=pricing_html.encode("utf-8"),
        html=pricing_html,
    )
    outline, slices_by_id, _ = slice_document(pricing_doc, "paid plan monthly minimum price per extra million requests")
    top = slices_by_id[outline[0]["slice_id"]]
    assert top.title == "Plans"
    assert "$7 per account" in top.content
    assert "$0.42 per additional million requests" in top.content
    assert "Vector storage add-on pricing" not in top.content

    limits_html = """<!doctype html><html><head><title>Functions Limits</title></head><body><main>
      <h1>Functions limits</h1>
      <section><h2>Account plan limits</h2>
        <p>Limits for the free and paid plans.</p>
        <table><tr><th>Feature</th><th>Free</th><th>Paid</th></tr>
          <tr><td>Requests</td><td>100,000/day</td><td>No limit</td></tr>
          <tr><td>CPU time</td><td>10 ms</td><td>5 min (default 30 s)</td></tr>
          <tr><td>Memory</td><td>128 MB</td><td>128 MB</td></tr>
          <tr><td>Subrequests</td><td>50/request</td><td>10,000/request</td></tr>
          <tr><td>Environment variables</td><td>64/Function</td><td>128/Function</td></tr>
          <tr><td>Function size</td><td>64 MiB</td><td>64 MiB</td></tr>
          <tr><td>Startup time</td><td>1 second</td><td>1 second</td></tr>
        </table>
      </section>
    </main></body></html>"""
    limits_doc = FetchedDoc(
        url="https://example.org/functions/limits",
        status=200,
        content_type="text/html",
        body_bytes=limits_html.encode("utf-8"),
        html=limits_html,
    )
    for query in ("functions paid plan", "functions paid plan limits"):
        outline, slices_by_id, _ = slice_document(limits_doc, query)
        top = slices_by_id[outline[0]["slice_id"]]
        assert top.kind == "table"
        assert "| CPU time | 10 ms | 5 min (default 30 s) |" in top.content
        assert "| Memory | 128 MB | 128 MB |" in top.content


def test_wikipedia_infobox_merges_established_founding_date_onto_lead() -> None:
    html = """<!doctype html><html><head><title>Example University</title></head><body><main>
      <table>
        <tr><th colspan="2">Example University</th></tr>
        <tr><th>Type</th><td>Private research university</td></tr>
        <tr><th>Established</th><td>September 8, 1701</td></tr>
        <tr><th>Founder</th><td>Example Founder</td></tr>
        <tr><th>Location</th><td>Example City</td></tr>
      </table>
      <p>Example University is a private research university in Example City. It is one of the oldest institutions in the region and was founded by charter in the colonial era, growing into a major center for teaching and research across many disciplines. Its library system, academic departments, and residential houses support students and faculty across the arts and sciences.</p>
      <section><h2>History</h2><p>Early history of the university curriculum and campus growth over several centuries.</p></section>
    </main></body></html>"""
    doc = FetchedDoc(
        url="https://en.wikipedia.org/wiki/Example_University",
        status=200,
        content_type="text/html",
        body_bytes=html.encode("utf-8"),
        html=html,
    )
    outline, slices_by_id, _ = slice_document(doc, "When was the university established?", max_outline=8)
    top = slices_by_id[outline[0]["slice_id"]]
    assert "September 8, 1701" in top.content
    assert "Example Founder" in top.content
    assert "private research university in Example City" in top.content


def test_security_isolation_and_patch_gap_merge_on_any_doc_path() -> None:
    html = """<!doctype html><html><head><title>Runtime Architecture</title></head><body><main>
      <h1>Runtime architecture</h1>
      <section><h2>Runtime isolation</h2><p>Every tenant runs in an isolated sandbox with separate memory and no cross-tenant data access.</p></section>
      <section><h2>Security patch gap</h2><p>Engine security patches ship to production in under 24 hours of publication.</p></section>
      <section><h2>Deployment regions</h2><p>Workloads can be placed in several geographic regions.</p></section>
    </main></body></html>"""
    doc = FetchedDoc(
        url="https://example.org/guide/runtime-architecture",
        status=200,
        content_type="text/html",
        body_bytes=html.encode("utf-8"),
        html=html,
    )
    outline, slices_by_id, _ = slice_document(doc, "tenant isolation and patch gap")
    top = slices_by_id[outline[0]["slice_id"]]
    assert "Runtime isolation" in top.title
    assert "Security patch gap" in top.title
    assert "isolated sandbox" in top.content
    assert "under 24 hours" in top.content


def test_pdf_acceptance_rate_ranks_first_and_merges_two_parts() -> None:
    pdf = pymupdf.open()
    p1 = pdf.new_page(width=612, height=792)
    p1.insert_textbox(pymupdf.Rect(50, 50, 560, 740), "General Chair welcome note. Conference location and schedule.", fontsize=11)

    p2 = pdf.new_page(width=612, height=792)
    filler = ("Reviewers and area chairs helped coordinate the peer review workflow cleanly. " * 45)
    p2_text = (
        "Message from the Program Chairs\n\n"
        f"{filler}\n\n"
        "Acceptance Rate. In total, there are 1,234 papers accepted to the Main Conference "
        "and 567 papers accepted to Findings out of 6,000 submissions."
    )
    p2.insert_textbox(pymupdf.Rect(50, 50, 560, 740), p2_text, fontsize=10)
    pdf_bytes = pdf.tobytes()
    pdf.close()

    doc = FetchedDoc(
        url="https://example.org/proceedings.pdf",
        status=200,
        content_type="application/pdf",
        body_bytes=pdf_bytes,
        html="",
    )
    outline, slices_by_id, _ = slice_document(doc, "total accepted papers main conference", max_outline=10)
    assert outline
    top = slices_by_id[outline[0]["slice_id"]]
    assert "1,234 papers accepted" in top.content
    assert "567 papers accepted" in top.content
