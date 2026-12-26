#!/usr/bin/env python3
"""Repeatable agent-search/1 quality check (offline tests + live contract smoke).

Zero secrets or API keys required. Intended to run cleanly from the repo root:
    .venv/bin/python scripts/check_engine_quality.py
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def _http_json(base: str, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 20.0) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def run_offline_tests() -> None:
    env = os.environ.copy()
    env["OPEN_WEB_FALLBACK"] = "0"
    res = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=ROOT,
        env=env,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Offline unit tests failed with exit code {res.returncode}")


def wait_for_health(base: str, timeout_s: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status, payload = _http_json(base, "GET", "/health", timeout=2.0)
            if status == 200:
                return payload
        except Exception as exc:
            last_err = exc
        time.sleep(0.3)
    raise RuntimeError(f"Server did not become healthy at {base}/health: {last_err}")


def run_live_smoke(port: int, url: str, query: str) -> None:
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "server.py"), "--port", str(port)],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = wait_for_health(base)
        assert health.get("status") == "ok" and health.get("contract") == "agent-search/1", health
        print("HEALTH:", 200, health)

        status, bad = _http_json(base, "POST", "/find", {"contract": "bad/0", "query": "test"})
        assert status == 400 and bad.get("error", {}).get("code") == "unsupported", (status, bad)
        print("BAD_CONTRACT:", status, bad["error"]["code"])

        status, found = _http_json(base, "POST", "/find", {"contract": "agent-search/1", "query": query})
        assert status == 200 and isinstance(found.get("results"), list) and found["results"], (status, found)
        top = found["results"][0]
        for key in ("url", "title", "trust", "why"):
            assert key in top, f"missing {key} in {top}"
        assert not any(w.get("code") == "injection" for w in found.get("warnings", [])), found.get("warnings")
        print("FIND:", status, f"count={len(found['results'])}", f"top_url={top['url']}", f"warnings={found.get('warnings', [])}")

        status, insp = _http_json(base, "POST", "/inspect", {"contract": "agent-search/1", "url": url, "query": query})
        assert status == 200 and isinstance(insp.get("outline"), list) and insp["outline"], (status, insp)
        assert not any(w.get("code") == "injection" for w in insp.get("warnings", [])), insp.get("warnings")
        slice_id = insp["outline"][0]["slice_id"]
        print("INSPECT:", status, f"outline={len(insp['outline'])}", f"top_slice={slice_id}", f"warnings={insp.get('warnings', [])}")

        status, opened = _http_json(base, "POST", "/open", {"contract": "agent-search/1", "url": url, "slice_id": slice_id})
        assert status == 200 and opened.get("slice_id") == slice_id and opened.get("content", "").strip(), (status, opened)
        assert not any(w.get("code") == "injection" for w in opened.get("warnings", [])), opened.get("warnings")
        print("OPEN:", status, f"slice_id={slice_id}", f"content_len={len(opened['content'])}", f"warnings={opened.get('warnings', [])}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify agent-search/1 unit tests and live HTTP contract.")
    parser.add_argument("--port", type=int, default=8799)
    parser.add_argument("--url", default="https://peps.python.org/pep-0585/")
    parser.add_argument("--query", default="PEP 585 type hinting generics")
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()

    if not args.skip_tests:
        run_offline_tests()
    run_live_smoke(args.port, args.url, args.query)
    print("ALL_CHECKS_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
