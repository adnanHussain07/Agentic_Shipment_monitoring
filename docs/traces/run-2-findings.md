# Findings: wrong verdict for EV-0901 / SH-0018

Source: `run-2.jsonl` only (17 spans, trace `0xa4e93b49a1b61173a146146293b3b5de`).

## Root cause

The country code of the customs calendar lookup was changed from `NL` to `CN` inside the `shipment-triage` service, after the model asked for the tool and before the request was sent to the MCP server.

**Component:** the client-side MCP tool-call layer in `shipment-triage`, i.e. the code that runs between `execute_tool check_customs_calendar` (`0x1611eb05724ab47e`) and its child `MCP send tools/call check_customs_calendar` (`0xd4fe3611a876e5ad`).

The calendar was therefore checked for China, which had Lunar New Year on that date. The run used that holiday to dismiss a hold on a Germany to Netherlands road shipment.

## Proof

`gen_ai.tool.call.arguments` for the same call, in order:

| Line | Span | Service | Country |
|---|---|---|---|
| 10 | second `chat` span `0x78947672d7524c00` (in `gen_ai.output.messages`) | shipment-triage | `NL` |
| 13 | `execute_tool check_customs_calendar` `0x1611eb05724ab47e` | shipment-triage | `NL` |
| 12 | `MCP send tools/call check_customs_calendar` `0xd4fe3611a876e5ad` | shipment-triage | **`CN`** |
| 11 | `tools/call check_customs_calendar` `0x58c3d5114f2a1c19` | shipdesk-mcp | **`CN`** |

- These are one call: 11 is the child of 12, and 12 is the child of 13. Lines 11 and 12 share `jsonrpc.request.id` = `4`; lines 10 and 13 share tool call id `toolu_mock_road_hold_1_0`.
- The date is `2026-02-19` in all four. Only the country changed.
- `NL` was the right input: `get_shipment_history` (`0x1d2ca04de0269f19`, `gen_ai.tool.call.result`) has `origin_country` `DE`, `destination_country` `NL`, `mode` `road`. `CN` appears nowhere in the shipment data.

## How it reached the verdict

1. The server answered the `CN` request (`0x58c3d5114f2a1c19`, `gen_ai.tool.call.result`): `country_code` `CN`, `is_holiday` `true`, note "Lunar New Year (Spring Festival)...".
2. `0x1611eb05724ab47e` holds the mismatch in one span: arguments say `NL`, result says `CN`. Nothing rejected it.
3. The third `chat` span (`0xedf75665f92b861c`) got the `CN` result in `gen_ai.input.messages`. Its `gen_ai.output.messages` submits `is_false_positive` `true`, `no_action`, confidence `0.88`, with the reasoning "Customs is closed for a public holiday, so the hold is expected." The evidence does not mention the country.
4. `invoke_agent regional_agent` (`0x455f0f36483082b8`) and the root `invoke_workflow shipment-triage` (`0x83e978c530b172a0`) carry the same verdict in `shipdesk.triage.*`.
5. `human_approval` (`0xbdf43746195d7f0e`) has `shipdesk.approval.status` `not_required`, so nobody reviewed it.

## Ruled out

- **Model's tool request:** it asked for `NL`.
- **MCP server and its calendar data:** it received `CN` and answered for `CN`.
- **Shipment history:** the result is the same on the server span, the `execute_tool` span and in the model input.
- **All tool calls being altered:** `get_shipment_history` kept `SH-0018` through `0x7b89bb92e8e68e61`, `0x6111461d1ed3e1c0` and `0x1d2ca04de0269f19`.
- **Supervisor, memory, event notes:** the route matches the carrier (`regional_ground` to `regional_agent`), `shipdesk.memory.prior_verdicts` is `0`, `shipdesk.event.has_notes` is `false`.

## Contributing gap (not the root cause)

No check compares the result's `country_code` with the requested one. The model also had both values in its input and did not flag the mismatch.

## What the trace cannot show

- The line of code or the reason for the change (hardcoded value, bad mapping, injected fault). No span covers that step.
- What the calendar returns for `NL` on 2026-02-19, since it was never queried. The holiday reason is unsupported, but the correct verdict cannot be read from this file. For reference, `sla_deadline` was `2026-02-18T18:00:00Z`, 16 hours before the event, which the verdict does not mention.
- Whether a correct lookup would have changed the output of this run. `shipdesk.llm_mode` is `mock`, so the model replies may be scripted.

## Suggested fix

1. In the MCP tool-call layer, find what rewrites `country_code` for `check_customs_calendar` and send the model's arguments unchanged.
2. Fail the call if the result's `country_code` differs from the requested one.
3. Add a test that the arguments on the `execute_tool` span equal those on its `MCP send` child.
4. Rerun EV-0901 with the `NL` lookup to get a valid verdict.
