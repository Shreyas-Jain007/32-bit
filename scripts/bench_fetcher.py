"""Benchmark B8 fast-path httpx vs persistent Playwright worker latency.

Run with:
    .venv/bin/python scripts/bench_fetcher.py
"""

from __future__ import annotations

import statistics
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fetcher import close_browser_worker, close_http_client, fetch_document

STATIC_HTML = (
    "<!doctype html><html><head><title>Static Docs</title></head><body>"
    "<main><h1>Pine Harbor Schedule</h1>"
    "<p>Weekend ferry departs at 08:30 from Dock A and returns at 17:15.</p>"
    "<p>Tickets open 25 minutes before departure with step-free boarding.</p>"
    "</main></body></html>"
).encode("utf-8")

SPA_HTML = (
    "<!doctype html><html><head><title>SPA Shell</title></head><body>"
    "<div id='app'>Loading...</div>"
    "<script>"
    "setTimeout(() => {"
    "  document.getElementById('app').textContent = 'Hydrated SPA content with 14 live replies and schedule.';"
    "}, 20);"
    "</script></body></html>"
).encode("utf-8")


class _BenchHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        body = SPA_HTML if self.path == "/spa" else STATIC_HTML
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _BenchHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"

    try:
        # Warm up both paths once.
        d_http_warm = fetch_document(f"{base}/static")
        assert not d_http_warm.used_browser
        d_spa_warm = fetch_document(f"{base}/spa", timeout_s=15.0)
        assert d_spa_warm.used_browser

        http_ms: list[float] = []
        for _ in range(10):
            t0 = time.perf_counter()
            doc = fetch_document(f"{base}/static")
            http_ms.append((time.perf_counter() - t0) * 1000.0)
            assert not doc.used_browser and doc.status == 200

        spa_ms: list[float] = []
        for _ in range(5):
            t0 = time.perf_counter()
            doc = fetch_document(f"{base}/spa", timeout_s=15.0)
            spa_ms.append((time.perf_counter() - t0) * 1000.0)
            assert doc.used_browser and doc.status == 200

        med_http = statistics.median(http_ms)
        med_spa = statistics.median(spa_ms)
        speedup = med_spa / med_http if med_http > 0 else float("inf")
        print(f"HTTP fast path (n=10): median={med_http:.2f} ms (min={min(http_ms):.2f}, max={max(http_ms):.2f})")
        print(f"Playwright worker (n=5): median={med_spa:.2f} ms (min={min(spa_ms):.2f}, max={max(spa_ms):.2f})")
        print(f"B8 speedup ratio: {speedup:.1f}x (target >= 3.0x)")
        assert speedup >= 3.0, f"Expected >=3x speedup, got {speedup:.2f}x"
    finally:
        close_browser_worker()
        close_http_client()
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
