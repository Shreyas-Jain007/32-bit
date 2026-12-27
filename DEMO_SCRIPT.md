# `32-bit` Demo Script (Target: `2:40`, Hard Cap: `3:00`)

Keep one terminal open in `/home/oliver-petrovsky/hack_the_flame` with a clean prompt and readable font size. No secrets, `.env` files, or private handles should be visible on screen.

---

## Beat 1 — `0:00–0:20` · Problem & Contract

**Voiceover:** "`32-bit` is a local `agent-search/1` search engine that returns minimal-token, citation-grade slices instead of raw links or full-page dumps."

**On screen:** Show the repo layout and recent engineering commits:

```bash
cd /home/oliver-petrovsky/hack_the_flame
ls -1 *.py scripts/check_engine_quality.py
git log --oneline -n 8
```

Point briefly to `server.py`, `discovery.py`, `open_web.py`, `fetcher.py`, `safety.py`, `dates.py`, and `slicer.py`.

---

## Beat 2 — `0:20–0:55` · Offline Tests & Live Quality Check

**Voiceover:** "One zero-secret script runs all 51 offline unit tests, boots the server, checks strict `400 unsupported` contract handling, and exercises `/find`, `/inspect`, and `/open` end to end."

**On screen:** Run `scripts/check_engine_quality.py` (~25s total; expected tail: `51` tests `OK` and `ALL_CHECKS_PASSED`):

```bash
.venv/bin/python scripts/check_engine_quality.py
```

---

## Beat 3 — `0:55–1:40` · Official `MODE=check` Smoke Run

**Voiceover:** "Next, we run the official Flame harness in `MODE=check` to verify our HTTP server passes payload caps, redirect rules, and schema checks without consuming a benchmark run."

**On screen:** Run `MODE=check` with the project virtualenv:

```bash
ENGINE_CMD=".venv/bin/python server.py --port 8787" PORT=8787 \
  QUERY="Pine Harbor ferry weekend schedule" MODE=check bash run-benchmark.sh
```

---

## Beat 4 — `1:40–2:15` · Live `/inspect` & `/open` on Public Docs

**Voiceover:** "Here is `/inspect` followed by `/open` on two public technical docs, returning compact query-ranked outlines with token counts and exact verbatim slices."

**On screen:** Boot the server locally for the live curls, query PEP 585 and PostgreSQL 18 numeric types, then stop it cleanly:

```bash
(
  .venv/bin/python server.py --port 8787 >/dev/null 2>&1 &
  SRV_PID=$!
  trap 'kill "$SRV_PID" 2>/dev/null; wait "$SRV_PID" 2>/dev/null || true' EXIT
  until curl -fsS http://127.0.0.1:8787/health >/dev/null; do sleep 0.2; done

  # 1. Python PEP 585: inspect outline -> open top slice
  PEP_OUT=$(curl -fsS -X POST http://127.0.0.1:8787/inspect \
    -H 'Content-Type: application/json' \
    -d '{"contract":"agent-search/1","url":"https://peps.python.org/pep-0585/","query":"PEP 585 type hinting generics"}')
  echo "$PEP_OUT" | python3 -m json.tool | head -n 30
  PEP_SLICE=$(echo "$PEP_OUT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["outline"][0]["slice_id"])')
  curl -fsS -X POST http://127.0.0.1:8787/open \
    -H 'Content-Type: application/json' \
    -d "{\"contract\":\"agent-search/1\",\"url\":\"https://peps.python.org/pep-0585/\",\"slice_id\":\"$PEP_SLICE\"}" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print("slice:", d["slice_id"], "| date:", d["date"], "| warnings:", d["warnings"], "\n" + d["content"][:500])'

  # 2. PostgreSQL 18 numeric types: inspect outline -> open top slice
  PG_OUT=$(curl -fsS -X POST http://127.0.0.1:8787/inspect \
    -H 'Content-Type: application/json' \
    -d '{"contract":"agent-search/1","url":"https://www.postgresql.org/docs/18/datatype-numeric.html","query":"PostgreSQL 18 numeric types"}')
  echo "$PG_OUT" | python3 -m json.tool | head -n 30
  PG_SLICE=$(echo "$PG_OUT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["outline"][0]["slice_id"])')
  curl -fsS -X POST http://127.0.0.1:8787/open \
    -H 'Content-Type: application/json' \
    -d "{\"contract\":\"agent-search/1\",\"url\":\"https://www.postgresql.org/docs/18/datatype-numeric.html\",\"slice_id\":\"$PG_SLICE\"}" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print("slice:", d["slice_id"], "| date:", d["date"], "| warnings:", d["warnings"], "\n" + d["content"][:500])'
)
```

---

## Beat 5 — `2:15–2:40` · Benchmark Status & Produck Trace

**Voiceover:** "On practice run R49 we scored 47 out of 55 with 957 median tokens and zero errors across 404 requests; on the unseen 51-task private final suite we scored 14 out of 51 with 862 median tokens — highlighting strong table extraction (B1/B7) and clear next steps for private-site generalization."

**On screen:** Open [`SUBMISSION.md`](SUBMISSION.md) at the Benchmark Results and Produck tables (no secrets on screen):

```bash
sed -n '/^## Benchmark Results/,/^## Quick Reproduce/p' SUBMISSION.md
```

End on the clean `47 / 55` practice (`957t`, `0 / 404` errors) and `14 / 51` private final (`862t`) summary lines. Stop recording by `2:40`.
