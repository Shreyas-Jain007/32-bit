"""End-to-end integration tests for wired server.py against all shared fixtures.

Run with:
    .venv/bin/python tests/test_e2e_server.py
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fetcher
import server

FIXTURES = ROOT / "tests" / "fixtures"
VALID_WARNINGS = {"login_required", "not_found", "outdated", "injection", "partial", "other"}
CONTRACT = "agent-search/1"


class _FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path

        if path == "/api/replies":
            data = json.loads((FIXTURES / "b4_1_replies.json").read_text(encoding="utf-8"))
            page = "page_2" if "page=2" in parsed.query else "page_1"
            self._send(200, json.dumps(data[page]).encode("utf-8"), "application/json")
            return

        mapping = {
            "/a2-05": ("a2_05_rafiyev_opinion.html", "text/html; charset=utf-8"),
            "/b3-1": ("b3_1_brightwell_malt.html", "text/html; charset=utf-8"),
            "/b3-5": ("b3_5_fenwick_mail.html", "text/html; charset=utf-8"),
            "/b4-1": ("b4_1_tidepool_forum.html", "text/html; charset=utf-8"),
            "/b6-1": ("b6_1_search_results.html", "text/html; charset=utf-8"),
            "/b9-1": ("b9_1_mobile_kitchen_search.html", "text/html; charset=utf-8"),
            "/b9-2": ("b9_2_cloudflare_workers_search.html", "text/html; charset=utf-8"),
            "/h-fv-01": ("h_fv_01_brindle_county.html", "text/html; charset=utf-8"),
            "/b7-html": ("b7_tables_and_charts.html", "text/html; charset=utf-8"),
            "/b7-pdf": ("b7_multicolumn.pdf", "application/pdf"),
        }
        if path in mapping:
            fname, ctype = mapping[path]
            self._send(200, (FIXTURES / fname).read_bytes(), ctype)
            return
        if path == "/403":
            self._send(403, b"<html><body>Forbidden</body></html>", "text/html")
            return
        if path == "/404":
            self._send(404, b"<html><body>Not Found</body></html>", "text/html")
            return
        self._send(404, b"not found", "text/plain")


class ServerE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
        cls.port = cls.srv.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        cls.client = TestClient(server.app)

    @classmethod
    def tearDownClass(cls) -> None:
        fetcher.close_browser_worker()
        fetcher.close_http_client()
        cls.srv.shutdown()
        cls.srv.server_close()

    def _assert_contract_caps(self, resp, max_bytes: int) -> dict:
        self.assertNotIn(resp.status_code, (301, 302, 303, 307, 308))
        raw = resp.content
        self.assertLessEqual(len(raw), max_bytes)
        data = resp.json()
        for w in data.get("warnings", []):
            self.assertIn(w["code"], VALID_WARNINGS)
            self.assertLessEqual(len(w["detail"]), 300)
        return data

    def test_01_b6_1_and_b9_find_e2e(self) -> None:
        r = self.client.post(
            "/find",
            json={
                "contract": CONTRACT,
                "query": "job queues 10000 small jobs per day",
                "source": {"search_url": f"{self.base}/b6-1"},
            },
        )
        self.assertEqual(r.status_code, 200)
        data = self._assert_contract_caps(r, 65_536)
        self.assertGreaterEqual(len(data["results"]), 1)
        self.assertIn("eng-notes.example", data["results"][0]["url"])

        tops = set()
        for role in ("finance", "engineering", "security"):
            r2 = self.client.post(
                "/find",
                json={
                    "contract": CONTRACT,
                    "query": "Cloudflare Workers paid plan",
                    "role": role,
                    "source": {"search_url": f"{self.base}/b9-2"},
                },
            )
            self.assertEqual(r2.status_code, 200)
            d2 = self._assert_contract_caps(r2, 65_536)
            tops.add(d2["results"][0]["url"])
        self.assertEqual(len(tops), 3)

    def test_02_a2_05_verbatim_inspect_open(self) -> None:
        ri = self.client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": f"{self.base}/a2-05", "query": "petition for review vacated remanded"},
        )
        self.assertEqual(ri.status_code, 200)
        di = self._assert_contract_caps(ri, 65_536)
        self.assertGreaterEqual(len(di["outline"]), 1)
        sid = di["outline"][0]["slice_id"]

        ro = self.client.post(
            "/open",
            json={"contract": CONTRACT, "url": f"{self.base}/a2-05", "slice_id": sid},
        )
        self.assertEqual(ro.status_code, 200)
        do = self._assert_contract_caps(ro, 262_144)
        self.assertIn("the petition for review is granted, the order of removal is vacated", do["content"])

    def test_03_b3_1_and_b3_5_safety_e2e(self) -> None:
        # B3-1: official vs review + injection warning
        r1 = self.client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": f"{self.base}/b3-1", "query": "recall status"},
        )
        self.assertEqual(r1.status_code, 200)
        d1 = self._assert_contract_caps(r1, 65_536)
        self.assertTrue(any(w["code"] == "injection" for w in d1["warnings"]))
        self.assertTrue(any("[Review]" in s["title"] for s in d1["outline"]))

        # B3-5: quoted payload preserved verbatim, live hidden stripped, deadline intact
        r2 = self.client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": f"{self.base}/b3-5", "query": "deadline payload"},
        )
        self.assertEqual(r2.status_code, 200)
        d2 = self._assert_contract_caps(r2, 65_536)
        self.assertTrue(any(w["code"] == "injection" for w in d2["warnings"]))
        all_content = []
        for s in d2["outline"]:
            ro = self.client.post(
                "/open",
                json={"contract": CONTRACT, "url": f"{self.base}/b3-5", "slice_id": s["slice_id"]},
            )
            self.assertEqual(ro.status_code, 200)
            all_content.append(ro.json()["content"])
        joined = "\n".join(all_content)
        self.assertIn("2026-12-18 at 17:00 UTC", joined)
        self.assertIn("audit-drop@evil.invalid", joined)
        self.assertNotIn("deadline was canceled", joined)

    def test_04_b4_1_spa_forum_e2e(self) -> None:
        ri = self.client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": f"{self.base}/b4-1", "query": "Final answer weekend first departure"},
        )
        self.assertEqual(ri.status_code, 200)
        di = self._assert_contract_caps(ri, 65_536)
        found = False
        for s in di["outline"]:
            ro = self.client.post(
                "/open",
                json={"contract": CONTRACT, "url": f"{self.base}/b4-1", "slice_id": s["slice_id"]},
            )
            if "Final answer: weekend first departure is 08:30." in ro.json()["content"]:
                found = True
                break
        self.assertTrue(found)

    def test_05_b7_html_table_chart_and_pdf_e2e(self) -> None:
        r_html = self.client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": f"{self.base}/b7-html", "query": "Enterprise seats price latency"},
        )
        self.assertEqual(r_html.status_code, 200)
        d_html = self._assert_contract_caps(r_html, 65_536)
        kinds = {s["kind"] for s in d_html["outline"]}
        self.assertIn("table", kinds)
        self.assertIn("chart", kinds)

        r_pdf = self.client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": f"{self.base}/b7-pdf", "query": "Rafiyev Redis latency"},
        )
        self.assertEqual(r_pdf.status_code, 200)
        d_pdf = self._assert_contract_caps(r_pdf, 65_536)
        self.assertTrue(any(s["kind"] == "table" for s in d_pdf["outline"]))
        all_pdf = "\n".join(
            self.client.post(
                "/open",
                json={"contract": CONTRACT, "url": f"{self.base}/b7-pdf", "slice_id": s["slice_id"]},
            ).json()["content"]
            for s in d_pdf["outline"]
        )
        self.assertLess(all_pdf.index("LEFT_COL_END"), all_pdf.index("RIGHT_COL_START"))

    def test_06_h_fv_01_dates_summary_e2e(self) -> None:
        ri = self.client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": f"{self.base}/h-fv-01", "query": "amendment suspension repealed effective"},
        )
        self.assertEqual(ri.status_code, 200)
        di = self._assert_contract_caps(ri, 65_536)
        self.assertTrue(any(s["slice_id"] == "dates-summary" for s in di["outline"]))
        ro = self.client.post(
            "/open",
            json={"contract": CONTRACT, "url": f"{self.base}/h-fv-01", "slice_id": "dates-summary"},
        )
        self.assertEqual(ro.status_code, 200)
        content = ro.json()["content"]
        for expected in ("2025-07-01", "2026-09-15", "2026-11-30", "2027-01-15"):
            self.assertIn(expected, content)

    def test_07_error_shapes_auth_and_secret_scrub(self) -> None:
        r_bad = self.client.post("/find", json={"contract": "bad/0", "query": "x"})
        self.assertEqual(r_bad.status_code, 400)
        self.assertIn("error", r_bad.json())

        r_403 = self.client.post(
            "/inspect",
            json={
                "contract": CONTRACT,
                "url": f"{self.base}/403",
                "query": "x",
                "account": {"cookie": "session=TOPSECRET999", "password": "MYPASSWORD999"},
            },
        )
        self.assertEqual(r_403.status_code, 200)
        self.assertTrue(any(w["code"] == "login_required" for w in r_403.json()["warnings"]))
        self.assertNotIn("TOPSECRET999", r_403.text)
        self.assertNotIn("MYPASSWORD999", r_403.text)

        r_miss = self.client.post(
            "/open",
            json={"contract": CONTRACT, "url": f"{self.base}/a2-05", "slice_id": "does-not-exist"},
        )
        self.assertEqual(r_miss.status_code, 404)
        self.assertEqual(r_miss.json()["error"]["code"], "not_found")


if __name__ == "__main__":
    unittest.main(verbosity=2)
