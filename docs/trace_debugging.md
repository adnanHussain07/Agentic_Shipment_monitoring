# Debugging a wrong triage from the trace alone

Curriculum 3.4. The exercise plants a bug, runs one triage, and asks for the cause using only the trace. If that isn't possible, the
spans are missing something.

**Result: the cause was found from the trace, in two blind tests. The first one found the changed value, but not on which side of the MCP
connection it changed, because one attribute was missing. With that attribute added, the second one named the exact step.**

## How the test was isolated

Two separate sessions, one per trace, each in an empty folder outside the repository with only its trace file: no source code, no docs, no git
history, no other traces.

| | Trace | Report, kept as written |
|---|---|---|
| Run 1 | [`run-1.jsonl`](traces/run-1.jsonl) | [`run-1-findings.md`](traces/run-1-findings.md) |
| Run 2, the same case with one attribute more | [`run-2.jsonl`](traces/run-2.jsonl) | [`run-2-findings.md`](traces/run-2-findings.md) |

- Both are mock runs with 17 spans. The file names are neutral, and a search of the files for words such as "bug", "wrong" and "demo" found nothing.
- The first session was told only this: the file is a trace of one triage run, the final verdict is wrong, find the root cause using only this file,
  and don't look outside the folder. It wasn't told the expected verdict.
- The second session was told: the file is a trace of one triage run, the final verdict is wrong, find the root cause and the exact component where
  it was introduced, name the spans and attributes, use only this file, and don't look outside the folder. It wasn't told the expected verdict or
  that a bug was planted.
- So the second question was more pointed: it asked for the component. The first session looked for it unasked and reported that the trace
  couldn't show it, so the new attribute is what made the answer possible.
- The span IDs and line numbers in both reports were checked against the traces afterwards, all of them match.
- Limit: this tests explaining a wrong triage. Noticing one in the first place is the job of the evals.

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

The parent IDs and the shared `jsonrpc.request.id` show that these spans belong to one call. The first report also rules out the agent's choice of
country, the shipment data, the calendar itself, the way back, routing, memory and injected text, each with the span that shows it.

**Compared with the planted bug:** correct, as far as run 1 could show. The exercise replaces the country code between the agent's tool span and the MCP client
(`WrongCountry` in `observability/inject_bug_demo.py`), which is between hops 2 and 3.

## What was missing

Hop 3. Without it the trace can't say whether our client sent `CN` or the server changed it, and that decides which code to fix. The MCP SDK
opens this span itself and records no arguments. Now it carries `gen_ai.tool.call.arguments` too, under the same redaction rule as the rest.

**Run 2 closes the gap.** `NL` at hop 2, **`CN` at hop 3**, `CN` at hop 4. The second session placed the change in our own service, in the code between
`execute_tool check_customs_calendar` and its child `MCP send tools/call check_customs_calendar`, and ruled out the server. That is exactly where
the bug is planted. It can't name the line of code, and no span could.

The first report lists more gaps. We left these as they are:

| Gap | Why |
|---|---|
| Are the server's arguments recorded before or after processing? | Before: they are taken from the request as it arrived, ahead of validation |
| System prompt and tool definitions | They would repeat in every span. `gen_ai.agent.version` is a hash of the prompt and shows which wording ran |
| Why no approval was needed | It follows from the action: `no_action` never needs one |
| No version on the server's spans | Worth adding once there are releases, in Phase 11 |

## Would the right country have changed the verdict?

Neither report could tell, because the runs were in mock mode. It would: the mock model of this exercise answers from the calendar result, and a
test runs the case both ways. The case also ran live on `claude-haiku-5-5`, once each way:

| | Without the bug | With the bug |
|---|---|---|
| Mock | `escalate_carrier` | `no_action`, wrong |
| Live | `escalate_carrier` | A second calendar check, then `needs_human_review` |

In that one live run the model didn't trust the result and asked for a person. That is a safe miss, not proof that it always notices.

## After the redaction rule was tightened

On 2026-12-28 the rule for tainted runs became stricter (decision 50 in [`PROGRESS.md`](PROGRESS.md)). The exercise was checked again, by comparing traces and not with a
new blind test:

- Neither run is tainted. The same run with the new code gives the same 17 spans as run 2 with the same attributes, apart from the root span, where
  `gen_ai.workflow.name` is now `gen_ai.agent.name`. So both reports still hold.
- The same case with a carrier note on the event, so that the run is tainted, still shows `NL` at hops 1 and 2, `CN` at hops 3 to 5, and the verdict. Only the
  model's reasoning and evidence are hidden.

## What to take from it

- Record a value on both sides of every boundary it crosses. One side alone shows that something is wrong, but not where.
- The result said `CN` next to a request for `NL`, and no code compared the two. Both reports point this out. Phase 09 added that check on 2026-12-29: a tool
  result that doesn't match its request is rejected and the run goes to a person (decision 51 in [`PROGRESS.md`](PROGRESS.md)).
