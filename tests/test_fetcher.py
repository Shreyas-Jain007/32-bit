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

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contracts import AccountCreds
from fetcher import _looks_like_login_wall, fetch_document

LONG_ARTICLE = " ".join(["distributed systems benchmarking latency throughput"] * 60)

FORUM_SHELL_HTML = """<!doctype html>
<html>
<head><title>Tidepool Thread</title></head>
<body>
  <h1>Tidepool Forum — Thread #42</h1>
  <p>14 replies</p>
  <div id="replies"></div>
  <button id="more-btn" type="button">Load more replies</button>
  <script>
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

PAGE_1_REPLIES = [{"author": f"user{i}", "text": f"Reply number {i} details"} for i in range(1, 8)]
PAGE_2_REPLIES = [{"author": f"user{i}", "text": f"Reply number {i} details"} for i in range(8, 15)]


class _PrimaryHandler(BaseHTTPRequestHandler):
    secondary_base_url = ""
    last_secondary_cookie = None

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, body: bytes, ctype: str, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/static":
            html = "<html><body><main><h1>Pine Harbor</h1><p>Weekend ferry departs at 08:30.</p></main></body></html>"
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/doc.pdf":
            pdf = b"%PDF-1.4\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n"
            self._send(200, pdf, "application/pdf")
        elif self.path == "/data.json":
            payload = json.dumps({"items": [{"id": 1, "name": "alpha"}]}).encode()
            self._send(200, payload, "application/json")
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
        elif self.path == "/api/replies?page=1":
            self._send(200, json.dumps({"replies": PAGE_1_REPLIES, "has_more": True}).encode(), "application/json")
        elif self.path == "/api/replies?page=2":
            self._send(200, json.dumps({"replies": PAGE_2_REPLIES, "has_more": False}).encode(), "application/json")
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
        # Use 'localhost' vs '127.0.0.1' so hostname differs cleanly.
        cls.base2 = f"http://localhost:{cls.port2}"
        _PrimaryHandler.secondary_base_url = cls.base2

        cls.t1 = threading.Thread(target=cls.srv1.serve_forever, daemon=True)
        cls.t2 = threading.Thread(target=cls.srv2.serve_forever, daemon=True)
        cls.t1.start()
        cls.t2.start()

    @classmethod
    def tearDownClass(cls) -> None:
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
        self.assertGreaterEqual(len(doc.xhr_json), 2)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
