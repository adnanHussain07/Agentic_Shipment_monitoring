# Phase 06 review

- **Date:** 2026-12-28
- **Commit reviewed:** `3641022` (branch `week2`)
- **Verdict:** pass with fixes. Every acceptance command passes and all tasks are done. Run CI (fix 1) before tagging
  `week2-done`. Fixes 2 and 3 are real but small code problems, the rest is evidence and test coverage.

No live model request was sent. The Claude Code and Claude Desktop answers were checked from the notes and screenshots, not repeated.

**Status on 2026-12-28:** fixes 2 to 6 are done, fix 1 is half done. Both CI jobs passed on GitHub for
`92128f3`, which has all of Phase 06 but not these fixes, so check them again after the next push. The code is in `9f90c41`, the latency script and the
docs are in the commit after it. The findings below describe `3641022` and were not changed.

- Windows: `poe check` 489 passed and 1 skipped, all 30 integration tests, the restart proof, and 36 CrewAI tests.
- Linux, in a container: 426 unit tests, 29 integration tests and the restart proof. `test_sdk_agent.py` and `test_prompts.py` were left out
  there, because the download of `claude-agent-sdk` was too slow. The proof needs a container with an init process.
- macOS: not tested. It uses the same code as Linux.

## Findings

| Item | Status | Evidence | Fix needed |
|---|---|---|---|
| Acceptance: `uv run poe check` | Pass | `484 passed, 33 deselected`, lint clean, mypy clean on 65 files | – |
| Acceptance: HTTP server, Inspector with a token | Pass | Three tools, exit 0. Without a token: 401. SH-9999: `isError: true` with `shipment_not_found`. No token in the server log | – |
| Acceptance: `scripts/prove_restart.py` | Pass | `PASS`, tools over MCP, no server process left behind | – |
| Acceptance: `git tag week2-done` | Open | Meant for after this review. Only `week1-done` exists | After 1 |
| Postgres integration tests | Pass | All 30, 22 of them for the server. Run in parts on separate databases, not as one `poe integration` | – |
| CrewAI project | Pass | `36 passed` after the core changes | – |
| CI | **Not proven** | `week2` is 5 commits ahead of `origin/week2`. The last green run is from 2026-12-27, so no Phase 06 code has run on GitHub or on Linux | 1 |
| Task 1: tools, resource, schemas | Pass | Four tools and `scorecard://{carrier}`. 2020-12 schemas, the same `ShipmentId` in `$defs` of three tools. `--strict` finds no problems | – |
| Task 1: errors | Partial | Structured, no stack traces. With the database down, ingest calls wait for each other | 3 |
| Task 1: auth | Partial | Wrong `iss`, audience, key, algorithm, type and an expired token all give 401. Scopes hold. A client renews an expired token by itself (tried with 3-second tokens). The key files are not private on Windows | 2 |
| Task 1: both transports, no session affinity | Pass | stdio and HTTP, new and older protocol, `stateless_http=True` | – |
| Task 2: graph over MCP | Pass | Postgres on both transports. SQLite works too: SH-0014 paused, was approved, one message in the outbox. No test covers that | 5 |
| Task 3: MCP Inspector | Pass | Repeated over stdio and HTTP with the command line version. The web page was never tried, and the notes say so | – |
| Task 3: Claude Code | Pass | The documented `claude mcp add` works in an empty configuration: `Connected` | – |
| Task 3: Claude Desktop | Partial | Two screenshots show the tools and both calls. Step 6 (SH-9999) has no result | 6 |
| Task 4: tests are meaningful | Pass | A real stdio process and a real HTTP server. Covers all the cases the phase file lists, plus a killed server and a changed result | 5 |
| Task 5: write-ups | Partial | 2.6, 2.7 and every 2.8 item are answered with links. The latency numbers can't be reproduced | 4 |
| Curriculum 2.5: "do not ship an unauthenticated HTTP MCP endpoint" | Pass | `/mcp` answers 401 without a token. Only the token and metadata endpoints are open | – |
| Curriculum 2.5: "OAuth 2.0 flow with `iss` validation and scoped tokens" | Pass | Client credentials, no browser login. Logged as a deviation, decision 38 | – |
| No duplicated domain code | Pass | Schemas, lookups and policy come from `packages/core` | – |
| Mock mode | Pass | Everything above ran in mock mode | – |
| No secrets | Pass | No key patterns in tracked files. `.env` and `data/` are ignored | – |
| `docs/PROGRESS.md`, README, spec | Pass | Rows 2.5a to 2.8 and 06, deviations, decisions and spend are filled in. Test counts (517, 484, 30) and lines of code (580, 180, 241) recounted, all match | 4 |

## Fixes

### Before the tag

1. [Partly done] **CI has never run on Phase 06.** It is also the first time the server process, the key files and the kill in the restart proof
   run on Linux. Fix: push `week2` when you are ready, check both jobs, then tag `week2-done`.

### Smaller

2. [Fixed] **The signing key and the client secrets are not private on Windows.** `app/mcp_server/auth.py:49` says "mkstemp makes the
   file readable for its owner only". That is true on Linux, not on Windows, which is the developer machine.
   - `icacls` on `signing_key.pem` and `clients.json`: `BUILTIN\Users` can read, `Authenticated Users` can modify.
   - Any other account on this machine can sign an executor token, or replace the key. `docs/PROGRESS.md` mentions the
     reading, not the writing.
   - Fix: restrict the folder with `icacls` when it is created on Windows, or correct the comment and document the limit.

3. [Fixed] **Ingest calls queue up while the database is down.** `LazyStore.get` holds its lock during the 10-second connection attempt
   (`app/mcp_server/server.py:50`).
   - Three ingest calls at once took 10, 20 and 30 seconds. Our client gives up after 30.
   - A read in between took 9 ms. Waiting calls do hold worker threads that reads need too, so many of them could block
     reads. That part follows from the code and was not tested.
   - Fix: remember a failed attempt for a few seconds and answer the waiting calls with the same error. Add a test.

4. [Fixed] **The latency numbers have no script and were not reproducible.** The same measurement, one call and the median of 200:

   | | `docs/PROGRESS.md` | This review |
   |---|---|---|
   | In process | 0.07 ms | 0.01 ms |
   | stdio | 12.8 ms | 1.6 ms |
   | HTTP | 23.1 ms | 2.7 ms |
   | First call, stdio / HTTP | 3.4 s / 0.6 s | 1.2 s / 0.2 s |

   - Everything is 3 to 9 times faster here, in process too, so the machine was probably busy the first time. The conclusion
     stays the same: MCP costs little next to a triage.
   - Fix: add a small script, measure on an idle machine, and update `docs/PROGRESS.md`, `docs/checkpoints/week2.md` and
     `docs/comparisons/week2_orchestration.md`.

5. [Fixed] **`notify_customer` over MCP on SQLite has no test.** The spec says the graph uses MCP on SQLite. The SQLite tests in
   `tests/unit/test_app_cli.py` never send a message. It works today, checked by hand. Such a test needs a way to give the server
   process its own database file, or it writes to `data/shipdesk.sqlite`. Fix: add that setting and one test, or say in
   the spec that this is untested.

6. [Fixed] **Claude Desktop: the unknown shipment was not recorded.** Fix: ask for SH-9999 once and fill in the row in
   `docs/mcp_client_tests.md`. Optional, the Inspector and the tests cover the error.
