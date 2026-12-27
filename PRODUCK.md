# Produck Build Trace & Workflow Notes (`32-bit`)

This file logs verified Produck steps run while building and checking the `agent-search/1` search engine (`feat/full-engine`).

## Verification Log

| Date (IST) | Step | Tool / Command | Observed Result |
| --- | --- | --- | --- |
| 2026-12-26 | Harness pairing & health check | `produck_status` (prior check) | `16/16` PASS (`daemon and token`, `PII model`, `trace upload`, `dashboard link: linked`, `Antigravity plugin`, `hosted judge`). |
| 2026-12-26 | Open shared hackathon brief | `/produck:draw-theme` (`produck_draw_theme`) | Completed; theme displayed in session. |
| 2026-12-26 | Personal workflow recall | `produck_search_personal_workflows` | Returned 1 local workflow (`produck-inspect-local-mcp-tool-definition`, unrelated). |
| 2026-12-26 | Network workflow discovery (2 distinct queries) | `produck_search_network_services` | Returned `services: []` for both FastAPI/HTTP API verification queries; proceeded independently per `find-workflow`. |
| 2026-12-26 | Repeatable offline + live quality check | `OPEN_WEB_FALLBACK=0 .venv/bin/python -m unittest discover -s tests` + live `/health`, invalid-contract `400`, `/find`, `/inspect`, `/open` against `https://peps.python.org/pep-0585/` | `51/51` unit tests OK (`23.184s`); `HEALTH: 200`, `BAD_CONTRACT: 400 unsupported`, `FIND: 200` (1 hit, `trust=0.72`, `warnings=[]`), `INSPECT: 200` (12 slices, `sec-003`, `warnings=[]`), `OPEN: 200` (`641` chars, `warnings=[]`); server stopped cleanly (`PORT_8799_FREE`). |
| 2026-12-26 | Workflow save nomination (current session) | `produck_propose_workflow_save` | Blocked with `HTTP 422`: *"Produck does not save this task as a workflow because it holds sensitive content, such as a credential."* (Earlier turns in this same conversation contained user-supplied API keys.) |
| 2026-12-26 | Post-nomination diagnostic | `produck_status` & `~/.produck/bin/produck doctor` | `14/16` PASS; `WARN historical task errors` (`1` sensitive-content rejection from above); `FAIL PII model` (`GET http://127.0.0.1:7457/mask-check`, `UND_ERR_SOCKET`). |
| 2026-12-27 | Clean subagent workflow check | Subagent `5796895b` (`scripts/check_engine_quality.py` + `produck_propose_workflow_save`) | `51/51` unit tests OK (`21.853s`, wall `24.459s`), `ALL_CHECKS_PASSED`; `produck_propose_workflow_save` still returned `HTTP 422` (shared parent session trace or `PII model` `UND_ERR_SOCKET` on `127.0.0.1:7457`); no new variant ID created. |

## Reusable Quality-Check Script

[scripts/check_engine_quality.py](scripts/check_engine_quality.py) encapsulates the zero-secret check so any fresh session can run and save it cleanly:

```bash
.venv/bin/python scripts/check_engine_quality.py
```

Optional flags: `--port <port>`, `--url <public_url>`, `--query <query>`, `--skip-tests`.

## Completing Workflow Save & Replay Check in a Clean Session

Because Produck refuses to save workflows from a session whose history contains credentials, finish Criteria #2 and #3 in a **brand-new chat with zero API keys or private logs**:

1. Verify `produck doctor` shows `PASS PII model` (retry if the daemon was restarting).
2. Prompt the clean session:
   > In `/home/oliver-petrovsky/hack_the_flame`, run `.venv/bin/python scripts/check_engine_quality.py` and confirm `51/51` tests pass plus `ALL_CHECKS_PASSED`. Then nominate/save this repeatable workflow in Produck.
3. Read the new `<variant-id>` from `~/.produck/bin/produck journeys`.
4. Run the replay check:
   ```bash
   ~/.produck/bin/produck check <variant-id> --before
   .venv/bin/python scripts/check_engine_quality.py --url https://www.postgresql.org/docs/18/datatype-numeric.html --query "PostgreSQL 18 numeric types"
   ~/.produck/bin/produck check <variant-id> --done
   ```
5. Append the exact `<variant-id>` and `produck check` output to the table above.
