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
