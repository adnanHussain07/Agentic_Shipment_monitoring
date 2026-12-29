# Wrong verdict on SH-0018 / EV-0901

Source: `run-1.jsonl` only (17 spans, trace `0x32a01844aa83153ade5598e19ef9ee6e`). "Line" is the line number in that file.

## 1. Root cause

The agent asked `check_customs_calendar` about **NL**, but the MCP server's span records the call as **CN**, so the country code was changed somewhere between the agent's tool call and the server's lookup. The server returned China's Lunar New Year holiday, and the agent used it to dismiss a hold on a DE to NL road shipment as an expected false positive needing no action.

The trace does not show which component changed the value (see section 4).

## 2. Proof

| Line | Span | span_id | Attribute | Value |
|---|---|---|---|---|
| 9 | `execute_tool get_shipment_history` | `0xdfb5b4d9310566ee` | `gen_ai.tool.call.result` | origin `DE`, destination `NL`, mode `road`; both scans in `DE` |
| 10 | second chat span | `0x9f684415c1a55d84` | `gen_ai.output.messages` | calls `check_customs_calendar` with `country_code: "NL"`, `date: "2026-02-19"` |
| 13 | `execute_tool check_customs_calendar` (client) | `0xfca3830a4008b39f` | `gen_ai.tool.call.arguments` | `{"country_code": "NL", "date": "2026-02-19"}` |
| 12 | `MCP send tools/call check_customs_calendar` (client) | `0xd4aeee2c12321db6` | `jsonrpc.request.id` | `4`; **no arguments recorded** |
| 11 | `tools/call check_customs_calendar` (server) | `0x715cf99b9762f0b1` | `gen_ai.tool.call.arguments` | `{"country_code": "CN", "date": "2026-02-19"}` **<- first wrong value** |
| 11, 13 | server and client tool spans | as above | `gen_ai.tool.call.result` | `country_code: "CN"`, `is_holiday: true`, `known_delay_window: true`, "Lunar New Year (Spring Festival)..." |
| 14 | third chat span | `0xb81d0878d43d76de` | `gen_ai.input.messages` | the NL call, answered by the CN result |
| 14 | same | same | `gen_ai.output.messages` | `customs_hold`, `is_false_positive: true`, `no_action`, confidence `0.88`, "Customs is closed for a public holiday, so the hold is expected." |
| 15, 17 | `invoke_agent regional_agent`, `invoke_workflow shipment-triage` | `0x54dfee8d27694adf`, `0x4ef08a52770bf41c` | `shipdesk.triage.*` | same verdict, unchanged |

**The NL and CN values belong to the same call.** The parent chain is line 11 -> 12 -> 13, lines 11 and 12 share `jsonrpc.request.id` `4`, and it is the only `check_customs_calendar` call in the trace.

### Contributing factor: nothing caught the mismatch

- The result says `CN` in plain text next to a request for `NL`, but it was accepted. The verdict's evidence says only "2026-02-19 is a holiday" and drops the country.
- Line 15 has `shipdesk.triage.review_reason: "none"`, and line 16 (`human_approval`, `0xa71a9583c209558a`) has `shipdesk.approval.status: "not_required"`.

### The history also argues against `no_action`

`sla_deadline` was `2026-02-18T18:00:00Z`. The event was at `2026-02-19T10:00:00Z`, 16 hours later, and the last scan was `2026-02-17T15:00:00Z`. The verdict mentions neither fact.

## 3. Other causes ruled out

| Candidate | Why not |
|---|---|
| Agent picked the wrong country or date | Its output (line 10) has `NL`, matching the destination, and the event date. |
| Bad shipment data | History is for the right shipment and carrier. The server and client results match (lines 5, 9), and CN appears nowhere in it. |
| Calendar looked up the wrong country's data | The result is labelled CN and matches the CN argument on the server span. The argument was already wrong. |
| Result altered on the way back | The server and client results are identical (lines 11, 13), and so is the copy given to the agent (line 14). |
| All tool arguments being corrupted | `get_shipment_history` arrived intact (`SH-0018` on lines 5 and 9), and the calendar call's `date` was unchanged. Only `country_code` changed. |
| Wrong routing | `regional_ground` went to `regional_agent` (line 1), which matches the event's carrier. |
| Influence from memory or injected text | `prior_verdicts: 0`, `tainted: false`, `injection_suspected: false`, and the event's `notes` is null. |
| Verdict changed after the agent submitted it | Lines 14, 15 and 17 agree. |
| Timeout, retry or truncated output | One call per tool, no error status or events, and every chat span finished with `tool_use`. Statuses are all `UNSET`, so this only shows that no error was recorded. |

**Not fully ruled out: weak reasoning as a second fault.** The agent missed the CN label and the SLA breach. This run cannot test that, because `shipdesk.llm_mode` is `mock` and the response ids look like fixtures (`msg_mock_road_hold_0` to `_2`). If the replies are scripted, the verdict may not change when the country code is fixed. The bad argument is still a real fault, but confirming the full chain needs a rerun with a live model.

## 4. Missing from the trace

1. **Arguments on the `MCP send` span (line 12), or the raw JSON-RPC request.** This is the most important gap. With it, `CN` on the wire would mean the client side changed the value; `NL` would mean the server side did.
2. **The server's arguments as received, before any processing.** Line 11 has one arguments value, and it is not clear whether it was recorded before or after any normalising, defaulting or wrapping.
3. **The correct NL calendar result for 2026-02-19.** It was never fetched, so the trace cannot prove that NL had no holiday.
4. **The expected verdict and the meaning of event code `HE`.** Neither is recorded, so I can show that this verdict's justification is invalid, but not what the exact correct verdict is.
5. **The system prompt and tool definitions.** No chat span includes them, and the `tools/list` spans (lines 7, 8) have no result. I could not check whether the agent was told to compare countries or consider the SLA.
6. **The approval rule.** `not_required` is recorded without the reason or threshold.
7. **Server build version.** `shipdesk-mcp` spans have no `service.version`, so the fault cannot be tied to a release.

**Next step:** record the arguments on the `MCP send` span and rerun the same event. That shows which side to fix. Separately, reject any calendar result whose `country_code` or `date` differs from the request.
