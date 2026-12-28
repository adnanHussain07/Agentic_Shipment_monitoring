# Debugging a wrong triage from the trace alone

Curriculum 3.4. The exercise plants a bug, runs one triage, and asks for the cause using only the trace. If that isn't possible, the
spans are missing something.

**Result: the cause was found from the trace. Which side of the MCP connection it was on was not, because one attribute was missing. That
attribute is added now, and `docs/traces/run-2.jsonl` is there to repeat the test.**

## How the test was isolated

- The trace is [`run-1.jsonl`](traces/run-1.jsonl), one mock run with 17 spans. The file name is neutral, and a search of the file for words
  such as "bug", "wrong" and "demo" found nothing.
- A separate session investigated it in an empty folder outside the repository. It had the trace file and nothing else: no source code, no
  docs, no git history, no other traces.
- Its report is [`run-1-findings.md`](traces/run-1-findings.md), kept as it was written. The span IDs and line numbers in it were checked against the trace
  afterwards, all of them match.
- Limit: the report doesn't record what the session was told beforehand. This test is about explaining a wrong triage. Noticing one is the job
  of the evals.

## The symptom

SH-0018, a road shipment from DE to NL, was held at customs on 2026-02-19, 16 hours past its SLA. The run called it a false positive and
recommended `no_action`.

## The cause

The agent asked `check_customs_calendar` about `NL`. The MCP server received `CN`. 19 February is in China's Lunar New Year holiday, so the
answer was "holiday", and a genuine hold was dismissed as expected.

| Hop | Span | Attribute | Value |
|---|---|---|---|
| 1. The agent decides | `chat claude-haiku-5-5`, the second one | `gen_ai.output.messages` | `country_code: "NL"` |
| 2. The tool call starts | `execute_tool check_customs_calendar` | `gen_ai.tool.call.arguments` | `"NL"` |
| 3. Our client sends it | `MCP send tools/call check_customs_calendar` | none in run 1 | **not recorded** |
| 4. The server receives it | `tools/call check_customs_calendar` | `gen_ai.tool.call.arguments` | **`"CN"`** |
| 5. The result comes back | both tool spans | `gen_ai.tool.call.result` | `"CN"`, `is_holiday: true` |
| 6. The verdict | `invoke_agent regional_agent` | `shipdesk.triage.*` | false positive, `no_action` |

The parent IDs and the shared `jsonrpc.request.id` show that these spans belong to one call. The report also rules out the agent's choice of
country, the shipment data, the calendar itself, the way back, routing, memory and injected text, each with the span that shows it.

**Compared with the planted bug:** correct. The exercise replaces the country code between the agent's tool span and the MCP client
(`WrongCountry` in `observability/inject_bug_demo.py`), which is between hops 2 and 3.

## What was missing

Hop 3. Without it the trace can't say whether our client sent `CN` or the server changed it, and that decides which code to fix. The MCP SDK
opens this span itself and records no arguments. Now it carries `gen_ai.tool.call.arguments` too, under the same redaction rule as the rest.

The same case again, in [`run-2.jsonl`](traces/run-2.jsonl): `NL` at hop 2, **`CN` at hop 3**, `CN` at hop 4. So the value changes on our side, before it is sent.
This was read by someone who knew the answer. A blind repeat with run 2 is still to be done.

The report lists more gaps. We left these as they are:

| Gap | Why |
|---|---|
| Are the server's arguments recorded before or after processing? | Before: they are taken from the request as it arrived, ahead of validation |
| System prompt and tool definitions | They would repeat in every span. `gen_ai.agent.version` is a hash of the prompt and shows which wording ran |
| Why no approval was needed | It follows from the action: `no_action` never needs one |
| No version on the server's spans | Worth adding once there are releases, in Phase 11 |

## Would the right country have changed the verdict?

The report couldn't tell, because the run was in mock mode. It would: the mock model of this exercise answers from the calendar result, and a
test runs the case both ways. The case also ran live on `claude-haiku-5-5`, once each way:

| | Without the bug | With the bug |
|---|---|---|
| Mock | `escalate_carrier` | `no_action`, wrong |
| Live | `escalate_carrier` | A second calendar check, then `needs_human_review` |

In that one live run the model didn't trust the result and asked for a person. That is a safe miss, not proof that it always notices.

## What to take from it

- Record a value on both sides of every boundary it crosses. One side alone shows that something is wrong, but not where.
- The result said `CN` next to a request for `NL`, and no code compared the two. A check that a result matches its request would have
  stopped this run. It isn't built yet, see the open questions in [`PROGRESS.md`](PROGRESS.md).
