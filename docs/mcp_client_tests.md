# MCP server: tested with three clients

Curriculum 2.5. The server is [`app/mcp_server/`](../app/mcp_server/), ready configs are in
[`app/mcp_server/configs/`](../app/mcp_server/configs/).

| Client | Transport | Protocol it used | Result |
|---|---|---|---|
| MCP Inspector 2.21.0 (its CLI) | stdio and HTTP | `2025-11-25` | Passed on 2026-12-28 |
| Claude Code 2.1.358 | stdio | `2026-07-28` | Passed on 2026-12-28 |
| Claude Desktop | stdio | Not recorded | Passed on 2026-12-28, by hand |

The first two speak different versions of the protocol, and one server answers both.

## What a client can do

| | Local stdio process | HTTP with a client token |
|---|---|---|
| `get_shipment_history`, `check_customs_calendar`, `scorecard://{carrier}` | Yes | Yes, scope `shipments:read` |
| `ingest_exception_event` | Yes, needs Postgres | Yes, scope `events:ingest`, needs Postgres |
| `notify_customer` | No | No. It needs a token for one approved message, see [`credentials.md`](credentials.md) |

Use SH-0001 or SH-0002 for client tests. SH-0015 holds a prompt injection on purpose, so keep it away from clients
that have other tools.

## 1. MCP Inspector

Over stdio, from the repository root:

```
npx @modelcontextprotocol/inspector --cli --config app/mcp_server/configs/inspector.json --server shipment-desk --method tools/list --strict
npx @modelcontextprotocol/inspector --cli --config app/mcp_server/configs/inspector.json --server shipment-desk --method tools/call --tool-name get_shipment_history --tool-arg shipment_id=SH-0001
npx @modelcontextprotocol/inspector --cli --config app/mcp_server/configs/inspector.json --server shipment-desk --method resources/read --uri scorecard://dhl
```

Over HTTP, with the server in one terminal and the Inspector in another:

```
uv run python -m app.mcp_server.main --transport http
uv run python -m app.mcp_server.main --print-token
npx @modelcontextprotocol/inspector --cli http://127.0.0.1:8765/mcp --header "Authorization: Bearer <token>" --method tools/list
```

A token is valid for 10 minutes. Leave out `--cli` for the web page and paste the same header there.

| Check | What we saw |
|---|---|
| `tools/list --strict`, stdio | Three tools, no schema problems, exit code 0 |
| History of SH-0001, stdio | The full history with `sla_deadline`, exit code 0 |
| `scorecard://dhl`, stdio | The scorecard as JSON |
| `tools/list`, HTTP with a token | The same three tools |
| Unknown SH-9999, HTTP | `isError: true` with `{"error":"shipment_not_found", ...}`, no stack trace |
| `notify_customer`, HTTP | "not found on server" |
| No token, HTTP | Refused, the Inspector asks for a login |

We ran the command line version, not the web page.

## 2. Claude Code

To add it permanently:

```
claude mcp add shipment-desk -- uv run --directory C:\path\to\shipment-monitoring-agents python -m app.mcp_server.main --transport stdio
```

We used a temporary config file instead, so nobody's own configuration changed:

```
claude -p "<question>" --model claude-haiku-5-5 --strict-mcp-config --mcp-config claude_code.json --tools "" --allowedTools mcp__shipment-desk__get_shipment_history mcp__shipment-desk__check_customs_calendar --max-turns 5
```

The question was whether the customs hold on SH-0001 is expected, and what the SLA deadline is. It connected, found
the three tools, called both read tools with the right arguments and answered correctly: a public holiday in
Germany, deadline 2026-01-06 00:30 UTC. It took 2 requests and 5.2 seconds. It also remarked that the deadline is long past,
because it knows today's date and not that the fixtures are from early 2026.

## 3. Claude Desktop (by hand)

1. In Claude Desktop, open Settings, then Developer, then **Edit Config**. This opens the right file for every kind of
   installation. The usual path is `%APPDATA%\Claude\claude_desktop_config.json`. The Microsoft Store version keeps it under
   `%LOCALAPPDATA%\Packages\Claude_<id>\LocalCache\Roaming\Claude\`.
2. Copy the `shipment-desk` entry from [`claude_desktop_config.json`](../app/mcp_server/configs/claude_desktop_config.json) into
   it and set the real path of this repository. If `uv` isn't found, use its full path (`where uv`).
3. Quit Claude Desktop from the tray icon and start it again.
4. Check that `shipment-desk` is running under Settings, Developer, and lists three tools without `notify_customer`.
5. Ask: "Use the shipment tools to get the history of SH-0002, then check the customs calendar for its country and date. Is the
   hold explained?"
6. Ask for SH-9999 too. It should explain that the shipment doesn't exist.

If it doesn't connect, look in the `logs` folder next to the config file.

What we saw on 2026-12-28, with the server added under the name `shipdesk`:

| Check | Result |
|---|---|
| Tools | Three: `check_customs_calendar`, `get_shipment_history`, `ingest_exception_event`. No `notify_customer` |
| SH-0002 | It called both read tools and answered that the holiday in China on 2026-02-17 explains the hold. It also pointed out that there are no scans after it |
| Unknown SH-9999 (step 6) | It reported `shipment_not_found` with our message, "No shipment with ID SH-9999. Check the ID or ask for human review." It didn't try again, because the error is marked as not retryable, and suggested checking the ID for a typo |

![The three tools Claude Desktop lists](local_mcp_tool_list.png)

![Claude Desktop calls both read tools for SH-0002](local_mcp_toolCall_claudeDesktop.png)
