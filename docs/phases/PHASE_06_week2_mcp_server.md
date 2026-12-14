# Phase 06 — Week 2: MCP server from scratch + Week 2 close-out

**Curriculum:** 2.5, 2.6, 2.7, 2.8 · **Spec:** §4, §9.1

## Goal
One MCP server exposing our tools/resources over **stdio and Streamable HTTP**, with OAuth,
structured errors and JSON Schema 2020-12 — verified against three real clients — and the
LangGraph specialists switched to call tools **through MCP**.

## Before coding
- Check the current MCP spec version and what the installed Python `mcp` SDK supports
  (the curriculum describes the 2026-07-28 stateless-core rewrite: no initialize handshake /
  session id, request-scoped elicitation, MRTR, hardened OAuth, JSON Schema 2020-12, deprecated
  Roots/Sampling/Logging). Implement what the SDK supports; record any gap in Deviations.

## Tasks
1. `app/mcp_server/`
   - `tools.py` — `get_shipment_history`, `check_customs_calendar`, `notify_customer` (outbox
     stub, marked as side-effecting), `ingest_exception_event` (stores a case for the API to
     triage — capstone req. 1). Schemas from core with shared `$defs`.
   - `resources.py` — `scorecard://{carrier}` (read-only data vs tools = actions).
   - `errors.py` — map `ToolError` to MCP error results the model can recover from.
   - `auth.py` — OAuth 2.0 bearer validation for HTTP: a tiny local issuer for dev (JWT, scopes
     `shipments:read`, `notify:write`, `events:ingest`), `iss` validation, audience check, short
     expiry. **No unauthenticated HTTP endpoint.** stdio is local-only.
   - `main.py` — `--transport stdio|http`, no session affinity on HTTP.
2. `app/graph/` — specialists use an MCP client (`app/tools/mcp_client.py`) instead of importing
   tools directly; keep an in-process fallback only for unit tests.
3. **Three clients** — `docs/mcp_client_tests.md` with exact steps + screenshots/notes for:
   MCP Inspector (`npx @modelcontextprotocol/inspector`), Claude Code (`claude mcp add ...`),
   Claude Desktop (config JSON for Windows path `%APPDATA%\Claude\claude_desktop_config.json`).
   Provide ready configs in `app/mcp_server/configs/`.
4. Tests: `tests/integration/test_mcp_server.py` — list tools/resources, call each tool, not-found
   error shape, HTTP without token → 401, wrong `iss` → rejected, insufficient scope → rejected.
5. Week 2 write-ups: finish `docs/comparisons/week2_orchestration.md`; add "Week 2" section to
   `docs/industry_variations.md` (region/DC specialists, supplier tiers, control tower as MCP client);
   `docs/checkpoints/week2.md` answering every 2.8 item with evidence links.

## Acceptance
```
uv run poe check
uv run python -m app.mcp_server.main --transport http   # then Inspector connects with a token
uv run python scripts/prove_restart.py                  # still PASS with tools over MCP
git tag week2-done   (after review)
```

## Update
`docs/PROGRESS.md` rows 2.5a, 2.5b, 2.6–2.8, phase 06; README map.

## Commit
`feat(week2): mcp server (stdio+http, oauth, 2020-12 schemas) and graph tools over mcp`
