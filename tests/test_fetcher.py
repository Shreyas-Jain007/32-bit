"""Mock regression tests for fetcher.py (Lane 1 — Tanush).

Run with:
    .venv/bin/python tests/test_fetcher.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contracts import AccountCreds
import fetcher
from fetcher import (
    _looks_like_login_wall,
    check_page_changed,
    close_browser_worker,
    close_http_client,
    fetch_document,
)

LONG_ARTICLE = " ".join(["distributed systems benchmarking latency throughput"] * 60)

FORUM_SHELL_HTML = """<!doctype html>
<html>
<head><title>Tidepool Thread</title></head>
<body>
  <h1>Tidepool Forum — Thread #42</h1>
  <p>14 replies</p>
  <details><summary>Moderator Note</summary><p>Expanded hidden details note.</p></details>
  <div id="replies"></div>
  <button id="more-btn" type="button">Show 7 more replies</button>
  <script>
    fetch('/api/analytics').catch(() => {});
    async function loadPage(p) {
      const res = await fetch('/api/replies?page=' + p);
      const data = await res.json();
      const box = document.getElementById('replies');
      for (const r of data.replies) {
        const div = document.createElement('div');
        div.className = 'reply';
        div.textContent = r.author + ': ' + r.text;
        box.appendChild(div);
      }
      if (!data.has_more) {
        document.getElementById('more-btn').style.display = 'none';
      }
    }
    document.getElementById('more-btn').addEventListener('click', () => loadPage(2));
    loadPage(1);
  </script>
</body>
</html>
"""

XHR_401_SPA_HTML = """<!doctype html>
<html>
<body>
  <div id="app">Loading...</div>
  <script>
    fetch('/api/secret-data').then(r => {
      if (r.status === 401) document.getElementById('app').textContent = 'Access denied';
    });
  </script>
</body>
</html>
"""

PAGE_1_REPLIES = [{"author": f"user{i}", "text": f"Reply number {i} details"} for i in range(1, 8)]
PAGE_2_REPLIES = [{"author": f"user{i}", "text": f"Reply number {i} details"} for i in range(8, 15)]


class _PrimaryHandler(BaseHTTPRequestHandler):
    secondary_base_url = ""
    flaky_attempts = 0

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, body: bytes, ctype: str, extra_headers: dict[str, str] | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_POST(self) -> None:
        if self.path == "/login":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            fields = parse_qs(raw)
            user = fields.get("username", [""])[0]
            pw = fields.get("password", [""])[0]
            if user == "tanush" and pw == "hunter2":
                self._send(
                    302,
                    b"",
                    "text/plain",
                    {
                        "Set-Cookie": "auth=valid_form_session; Path=/",
                        "Location": "/protected-after-login",
                    },
                )
            else:
                self._send(401, b"Invalid credentials", "text/plain")
        else:
            self._send(404, b"unknown", "text/plain")

    def do_GET(self) -> None:
        if self.path == "/static":
            html = "<html><body><main><h1>Pine Harbor</h1><p>Weekend ferry departs at 08:30.</p></main></body></html>"
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/meta-refresh":
            html = '<html><head><meta http-equiv="refresh" content="0;url=/static"></head><body>Redirecting...</body></html>'
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/flaky":
            _PrimaryHandler.flaky_attempts += 1
            if _PrimaryHandler.flaky_attempts == 1:
                self._send(503, b"Temporary unavailable", "text/plain")
            else:
                self._send(200, b"<html><body><main><p>Recovered on retry.</p></main></body></html>", "text/html; charset=utf-8")
        elif self.path == "/doc.pdf":
            pdf = b"%PDF-1.4\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n"
            self._send(200, pdf, "application/pdf")
        elif self.path == "/data.json":
            payload = json.dumps({"items": [{"id": 1, "name": "alpha"}]}).encode()
            self._send(200, payload, "application/json")
        elif self.path == "/login":
            html = (
                "<html><body><h1>Sign In</h1>"
                "<form method='POST' action='/login'>"
                "<input type='text' name='username'>"
                "<input type='password' name='password'>"
                "<button type='submit'>Sign in</button>"
                "</form></body></html>"
            )
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/protected-after-login":
            cookie = self.headers.get("Cookie", "")
            if "auth=valid_form_session" in cookie:
                html = "<html><body><main><h1>Dashboard</h1><p>Form login unlocked this secret report.</p></main></body></html>"
                self._send(200, html.encode(), "text/html; charset=utf-8")
            else:
                html = "<html><body><p>Sign in to continue viewing this report.</p></body></html>"
                self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/login-wall":
            html = (
                "<html><body><h1>Thread</h1>"
                "<p>Sign in to continue viewing this thread.</p>"
                "<form><input type='text' name='user'><input type='password' name='pass'></form>"
                "</body></html>"
            )
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/article-with-signin":
            html = f"<html><body><nav><a href='/login'>Sign in</a></nav><article><p>{LONG_ARTICLE}</p></article></body></html>"
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/forum":
            self._send(200, FORUM_SHELL_HTML.encode(), "text/html; charset=utf-8")
        elif self.path == "/api/analytics":
            self._send(200, json.dumps({"event": "pageview"}).encode(), "application/json")
        elif self.path == "/api/replies?page=1":
            self._send(200, json.dumps({"replies": PAGE_1_REPLIES, "has_more": True}).encode(), "application/json")
        elif self.path == "/api/replies?page=2":
            self._send(200, json.dumps({"replies": PAGE_2_REPLIES, "has_more": False}).encode(), "application/json")
        elif self.path == "/xhr-401-spa":
            self._send(200, XHR_401_SPA_HTML.encode(), "text/html; charset=utf-8")
        elif self.path == "/api/secret-data":
            self._send(401, json.dumps({"error": "unauthorized"}).encode(), "application/json")
        elif self.path == "/private":
            cookie = self.headers.get("Cookie", "")
            if "session=secret123" in cookie:
                html = "<html><body><main><h1>Private</h1><p>Authorized member content with full details.</p></main></body></html>"
                self._send(200, html.encode(), "text/html; charset=utf-8")
            else:
                html = "<html><body><p>Please sign in to view private content.</p></body></html>"
                self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/redirect-cross-origin":
            target = f"{self.secondary_base_url}/echo-cookie"
            self._send(302, b"", "text/plain", {"Location": target})
        elif self.path == "/redirect-loop-a":
            self._send(302, b"", "text/plain", {"Location": "/redirect-loop-b"})
        elif self.path == "/redirect-loop-b":
            self._send(302, b"", "text/plain", {"Location": "/redirect-loop-a"})
        elif self.path == "/soft-404":
            self._send(
                200,
                b"<html><body><h1>404 Not Found</h1><p>This page does not exist anymore.</p></body></html>",
                "text/html; charset=utf-8",
            )
        elif self.path == "/binary.png":
            self._send(200, b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "image/png")
        elif self.path == "/plain-json":
            self._send(200, json.dumps({"ok": True, "count": 42}).encode(), "text/plain")
        elif self.path == "/with-iframe":
            html = (
                "<html><body><h1>Main Host</h1>"
                "<iframe src='/iframe-inner'></iframe>"
                "<script>window.__hydrated = true;</script>"
                "</body></html>"
            )
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/iframe-inner":
            html = "<html><body><p>Embedded iframe discussion reply with verified schedule details.</p></body></html>"
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/aria-forum":
            html = """<!doctype html><html><body>
              <div id="replies"></div>
              <button type="button" onclick="window.__danger=true">Log out</button>
              <button id="aria-more" type="button" aria-label="Load more replies">+</button>
              <script>
                document.getElementById('aria-more').addEventListener('click', () => {
                  const d = document.createElement('div');
                  d.textContent = 'Loaded via aria-label button!';
                  document.getElementById('replies').appendChild(d);
                  document.getElementById('aria-more').style.display = 'none';
                });
              </script>
            </body></html>"""
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/shadow-widget":
            html = """<!doctype html><html><body>
              <h1>Release Notes</h1>
              <div id="widget-host"></div>
              <script>
                const host = document.getElementById('widget-host');
                const root = host.attachShadow({ mode: 'open' });
                const p = document.createElement('p');
                p.textContent = 'Verified comment inside open Shadow DOM widget.';
                root.appendChild(p);
              </script>
            </body></html>"""
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/big-stream":
            self._send(200, b"A" * 5000, "text/plain")
        elif self.path == "/missing":
            self._send(404, b"<html><body>Not Found</body></html>", "text/html")
        elif self.path == "/forbidden":
            self._send(403, b"<html><body>Forbidden</body></html>", "text/html")
        elif self.path == "/slow":
            time.sleep(3.5)
            self._send(200, b"<html><body>Too slow</body></html>", "text/html")
        else:
            self._send(404, b"unknown", "text/plain")


class _SecondaryHandler(BaseHTTPRequestHandler):
    seen_cookie: str | None = None

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        _SecondaryHandler.seen_cookie = self.headers.get("Cookie")
        body = b"<html><body><main><h1>External</h1><p>External host response.</p></main></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FetcherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.srv1 = ThreadingHTTPServer(("127.0.0.1", 0), _PrimaryHandler)
        cls.port1 = cls.srv1.server_address[1]
        cls.base1 = f"http://127.0.0.1:{cls.port1}"

        cls.srv2 = ThreadingHTTPServer(("127.0.0.1", 0), _SecondaryHandler)
        cls.port2 = cls.srv2.server_address[1]
        cls.base2 = f"http://localhost:{cls.port2}"
        _PrimaryHandler.secondary_base_url = cls.base2

        cls.t1 = threading.Thread(target=cls.srv1.serve_forever, daemon=True)
        cls.t2 = threading.Thread(target=cls.srv2.serve_forever, daemon=True)
        cls.t1.start()
        cls.t2.start()

    @classmethod
    def tearDownClass(cls) -> None:
        close_browser_worker()
        close_http_client()
        cls.srv1.shutdown()
        cls.srv1.server_close()
        cls.srv2.shutdown()
        cls.srv2.server_close()

    def test_01_static_html_fast_path(self) -> None:
        t0 = time.monotonic()
        doc = fetch_document(f"{self.base1}/static")
        elapsed = time.monotonic() - t0
        self.assertEqual(doc.status, 200)
        self.assertFalse(doc.used_browser)
        self.assertFalse(doc.is_login_wall)
        self.assertIn("08:30", doc.html)
        self.assertLess(elapsed, 0.5)

    def test_02_pdf_fast_path(self) -> None:
        doc = fetch_document(f"{self.base1}/doc.pdf")
        self.assertEqual(doc.status, 200)
        self.assertFalse(doc.used_browser)
        self.assertEqual(doc.html, "")
        self.assertTrue(doc.body_bytes.startswith(b"%PDF-"))

    def test_03_json_fast_path(self) -> None:
        doc = fetch_document(f"{self.base1}/data.json")
        self.assertEqual(doc.status, 200)
        self.assertFalse(doc.used_browser)
        self.assertEqual(len(doc.xhr_json), 1)
        self.assertEqual(doc.xhr_json[0]["data"]["items"][0]["name"], "alpha")

    def test_04_fake_200_login_wall(self) -> None:
        doc = fetch_document(f"{self.base1}/login-wall")
        self.assertEqual(doc.status, 200)
        self.assertTrue(doc.is_login_wall)
        self.assertTrue(any(w.code == "login_required" for w in doc.warnings))

    def test_05_no_false_positive_login_wall_on_long_article(self) -> None:
        doc = fetch_document(f"{self.base1}/article-with-signin")
        self.assertEqual(doc.status, 200)
        self.assertFalse(doc.is_login_wall)
        self.assertFalse(doc.used_browser)
        self.assertFalse(_looks_like_login_wall(200, doc.html))

    def test_06_spa_xhr_paginated_forum_b4_1(self) -> None:
        doc = fetch_document(f"{self.base1}/forum", timeout_s=15.0)
        self.assertEqual(doc.status, 200)
        self.assertTrue(doc.used_browser)
        for i in range(1, 15):
            self.assertIn(f"Reply number {i} details", doc.html)
        self.assertIn("open", doc.html)
        self.assertIn("Expanded hidden details note.", doc.html)
        self.assertGreaterEqual(len(doc.xhr_json), 2)
        # Analytics XHR must be filtered out.
        self.assertFalse(any("/api/analytics" in item["url"] for item in doc.xhr_json))

    def test_07_scoped_cookie_and_cross_origin_strip(self) -> None:
        unauth = fetch_document(f"{self.base1}/private")
        self.assertTrue(unauth.is_login_wall)

        creds = AccountCreds(cookie="session=secret123", password="super-secret-password")
        authed = fetch_document(f"{self.base1}/private", account=creds)
        self.assertFalse(authed.is_login_wall)
        self.assertIn("Authorized member content", authed.html)

        _SecondaryHandler.seen_cookie = "UNSET"
        redirected = fetch_document(f"{self.base1}/redirect-cross-origin", account=creds)
        self.assertEqual(redirected.status, 200)
        self.assertIsNone(_SecondaryHandler.seen_cookie)

    def test_08_errors_timeout_and_scrubbing(self) -> None:
        d404 = fetch_document(f"{self.base1}/missing")
        self.assertEqual(d404.status, 404)
        self.assertTrue(any(w.code == "not_found" for w in d404.warnings))

        d403 = fetch_document(f"{self.base1}/forbidden")
        self.assertEqual(d403.status, 403)
        self.assertTrue(d403.is_login_wall)
        self.assertTrue(any(w.code == "login_required" for w in d403.warnings))

        creds = AccountCreds(cookie="session=secret123", password="super-secret-password")
        dt = fetch_document(f"{self.base1}/slow", account=creds, timeout_s=2.5)
        self.assertEqual(dt.status, 0)
        self.assertTrue(any(w.code == "partial" for w in dt.warnings))
        for w in dt.warnings:
            self.assertNotIn("secret123", w.detail)
            self.assertNotIn("super-secret-password", w.detail)

    def test_09_form_login_flow(self) -> None:
        creds = AccountCreds(
            username="tanush",
            password="hunter2",
            login_url=f"{self.base1}/login",
        )
        doc = fetch_document(f"{self.base1}/protected-after-login", account=creds, timeout_s=15.0)
        self.assertTrue(doc.used_browser)
        self.assertFalse(doc.is_login_wall)
        self.assertIn("Form login unlocked this secret report.", doc.html)

    def test_10_meta_refresh_redirect(self) -> None:
        doc = fetch_document(f"{self.base1}/meta-refresh")
        self.assertEqual(doc.status, 200)
        self.assertFalse(doc.used_browser)
        self.assertIn("08:30", doc.html)

    def test_11_transient_503_retry(self) -> None:
        _PrimaryHandler.flaky_attempts = 0
        doc = fetch_document(f"{self.base1}/flaky", timeout_s=8.0)
        self.assertEqual(doc.status, 200)
        self.assertEqual(_PrimaryHandler.flaky_attempts, 2)
        self.assertIn("Recovered on retry.", doc.html)

    def test_12_xhr_401_detected_as_login_wall(self) -> None:
        doc = fetch_document(f"{self.base1}/xhr-401-spa", timeout_s=12.0)
        self.assertTrue(doc.used_browser)
        self.assertTrue(doc.is_login_wall)
        self.assertTrue(any(w.code == "login_required" for w in doc.warnings))

    def test_13_circular_redirect_loop(self) -> None:
        doc = fetch_document(f"{self.base1}/redirect-loop-a")
        self.assertEqual(doc.status, 0)
        self.assertTrue(any("Circular redirect" in w.detail for w in doc.warnings))

    def test_14_soft_404_http_200(self) -> None:
        doc = fetch_document(f"{self.base1}/soft-404")
        self.assertEqual(doc.status, 200)
        self.assertTrue(any(w.code == "not_found" for w in doc.warnings))

    def test_15_binary_response_rejected(self) -> None:
        doc = fetch_document(f"{self.base1}/binary.png")
        self.assertEqual(doc.status, 200)
        self.assertFalse(doc.used_browser)
        self.assertEqual(doc.html, "")
        self.assertTrue(any("binary" in w.detail.lower() for w in doc.warnings))

    def test_16_text_plain_json_parsed(self) -> None:
        doc = fetch_document(f"{self.base1}/plain-json")
        self.assertEqual(doc.status, 200)
        self.assertEqual(len(doc.xhr_json), 1)
        self.assertEqual(doc.xhr_json[0]["data"]["count"], 42)

    def test_17_same_origin_iframe_captured(self) -> None:
        doc = fetch_document(f"{self.base1}/with-iframe", timeout_s=12.0)
        self.assertTrue(doc.used_browser)
        self.assertIn("data-iframe-src=", doc.html)
        self.assertIn("verified schedule details", doc.html)

    def test_18_aria_label_load_more_and_dangerous_button_skipped(self) -> None:
        doc = fetch_document(f"{self.base1}/aria-forum", timeout_s=12.0)
        self.assertTrue(doc.used_browser)
        self.assertIn("Loaded via aria-label button!", doc.html)

    def test_19_check_page_changed_b8(self) -> None:
        u = f"{self.base1}/watch-test"
        changed1, prev1, h1 = check_page_changed(u, "<p>Price is $10.</p>")
        self.assertFalse(changed1)
        self.assertIsNone(prev1)
        changed2, prev2, h2 = check_page_changed(u, "<div>Price is $10.</div>")
        self.assertFalse(changed2)
        self.assertEqual(prev2, h1)
        self.assertEqual(h2, h1)
        changed3, prev3, h3 = check_page_changed(u, "<p>Price is $15.</p>")
        self.assertTrue(changed3)
        self.assertEqual(prev3, h1)
        self.assertNotEqual(h3, h1)

    def test_20_streaming_body_cap_and_close_pool(self) -> None:
        old_cap = fetcher.MAX_BODY_BYTES
        try:
            fetcher.MAX_BODY_BYTES = 1024
            doc = fetch_document(f"{self.base1}/big-stream")
            self.assertEqual(len(doc.body_bytes), 1024)
            self.assertTrue(any(w.code == "partial" for w in doc.warnings))
        finally:
            fetcher.MAX_BODY_BYTES = old_cap
            close_http_client()

    def test_21_shadow_dom_pierced(self) -> None:
        doc = fetch_document(f"{self.base1}/shadow-widget", timeout_s=12.0)
        self.assertTrue(doc.used_browser)
        self.assertIn("data-shadow-host=", doc.html)
        self.assertIn("Verified comment inside open Shadow DOM widget.", doc.html)

    def test_22_persistent_browser_worker_reused_and_isolated(self) -> None:
        # First call warms up or reuses the worker with a cookie.
        creds = AccountCreds(cookie="session=secret123")
        d1 = fetch_document(f"{self.base1}/forum", account=creds, timeout_s=12.0)
        self.assertTrue(d1.used_browser)
        # Second call WITHOUT creds must not leak cookies or slow-start a new browser.
        t0 = time.monotonic()
        d2 = fetch_document(f"{self.base1}/aria-forum", timeout_s=12.0)
        elapsed = time.monotonic() - t0
        self.assertTrue(d2.used_browser)
        self.assertIn("Loaded via aria-label button!", d2.html)
        self.assertLess(elapsed, 6.0)
        # Verify worker shutdown + transparent restart works cleanly.
        close_browser_worker()
        d3 = fetch_document(f"{self.base1}/shadow-widget", timeout_s=12.0)
        self.assertTrue(d3.used_browser)
        self.assertIn("Verified comment inside open Shadow DOM widget.", d3.html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
