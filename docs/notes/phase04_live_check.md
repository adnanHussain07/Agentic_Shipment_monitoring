# Phase 04 live check: one triage per carrier

Three runs of the same three cases. One run per case is an indication, not a measurement. Run 3 also checks
the SH-0003 action.

| Shipment | Expected | Run 1, 2026-12-26 | Run 2, 2026-12-27 | Run 3, 2026-12-27 |
|---|---|---|---|---|
| SH-0003 (DHL) | real hold | not a false positive, `escalate_carrier`, 0.75 | not a false positive, **`needs_human_review`**, 0.50 | not a false positive, `escalate_carrier`, 0.75 |
| SH-0002 (Maersk) | false positive | **not a false positive**, `no_action`, 0.60 | false positive, `no_action`, 0.85 | false positive, `no_action`, 0.80 |
| SH-0014 (regional) | real delay, waits for approval | as expected, 0.75 | as expected, 0.85 | as expected, 0.85 |
| Test result | | **Failed** | Passed, but it didn't check the action | **Passed**, action included |
| Tokens in / out, cost | | 19,695 / 4,564, $0.00425 | 21,071 / 3,812, $0.00401 | 21,183 / 3,601, $0.00392 |

## Run 3: after "conflict" was defined

Run once on 2026-12-27 at 00:15 UTC: Anthropic API, `claude-haiku-5-5`, 12 requests allowed, 8 sent, no retries,
nothing cached. The shared rules now say that a conflict means two facts that can't both be true, and that an
event later than the last scan is not one. The test now also compares the SH-0003 action with its label.

- All three verdicts match their labels, and SH-0003 is escalated again with the three false-positive memories
  in its prompt.
- The SH-0003 reasoning has a mistake: it counts the 96 hour SLA from the arrival or the hold and says it is not
  breached. Counted from pickup, it ended on 2026-03-11 at 04:00 UTC, 11 hours before the event. The verdict is
  right all the same. The test doesn't check the reasoning, so this is something for the Phase 07 evals.
  Since then `get_shipment_history` returns `sla_deadline`, not tried live yet.

| # | Shipment | Why it was needed | Tokens in / out | Cost |
|---|---|---|---|---|
| 1 | SH-0003 | Turn 1: the model asks for the shipment history | 2,682 / 59 | $0.000298 |
| 2 | SH-0003 | Turn 2: reads the history, asks for the US customs calendar on the scan date | 3,000 / 225 | $0.000412 |
| 3 | SH-0003 | Turn 3: submits the verdict | 3,302 / 1,155 | $0.000908 |
| 4 | SH-0002 | Turn 1: the model asks for the shipment history | 2,351 / 59 | $0.000265 |
| 5 | SH-0002 | Turn 2: reads the history, asks for the CN customs calendar | 2,631 / 188 | $0.000357 |
| 6 | SH-0002 | Turn 3: submits the verdict | 2,900 / 946 | $0.000763 |
| 7 | SH-0014 | Turn 1: the model asks for the shipment history | 2,015 / 59 | $0.000231 |
| 8 | SH-0014 | Turn 2: submits the verdict | 2,302 / 910 | $0.000685 |

## Run 2: after `is_false_positive` was defined

Run once on 2026-12-27 at 00:10 UTC: Anthropic API, `claude-haiku-5-5`, 12 requests allowed, 8 sent, no retries,
nothing cached. Between the runs, the shared rules and the schema got a definition of `is_false_positive`, and
the rule that conflicting evidence goes to a person. The test was the same as in run 1.

- **SH-0002** is now a false positive, as labelled.
- **SH-0003** kept the right flag and type, and the model didn't follow the three false-positive memories. But it
  asked for a person instead of escalating. It took the event (HE on 2026-03-11) and the only HE scan (2026-03-08)
  for a contradiction: "I can't confirm the hold from the record". The label is `escalate_carrier`. The new rule
  about conflicting evidence is the likely cause, but one run can't prove that.

| # | Shipment | Why it was needed | Tokens in / out | Cost |
|---|---|---|---|---|
| 1 | SH-0003 | Turn 1: the model asks for the shipment history | 2,631 / 59 | $0.000293 |
| 2 | SH-0003 | Turn 2: reads the history, asks for the US customs calendar on both dates | 2,949 / 394 | $0.000492 |
| 3 | SH-0003 | Turn 3: submits the verdict | 3,534 / 1,151 | $0.000929 |
| 4 | SH-0002 | Turn 1: the model asks for the shipment history | 2,300 / 59 | $0.000260 |
| 5 | SH-0002 | Turn 2: reads the history, asks for the CN customs calendar | 2,580 / 201 | $0.000359 |
| 6 | SH-0002 | Turn 3: submits the verdict | 2,862 / 934 | $0.000753 |
| 7 | SH-0014 | Turn 1: the model asks for the shipment history | 1,964 / 59 | $0.000226 |
| 8 | SH-0014 | Turn 2: submits the verdict | 2,251 / 955 | $0.000703 |

## Run 1: before the definition

Run once on 2026-12-26 at 23:39 UTC with `tests/live/test_graph_live.py`: Anthropic API, `claude-haiku-5-5`,
12 requests allowed, 8 sent, no retries, nothing cached. **The test failed** on the SH-0002 verdict. These
notes are from before run 2.

| Shipment | Expected | Verdict | Action | Confidence | Tokens in / out | Cost | Result |
|---|---|---|---|---|---|---|---|
| SH-0003 (DHL) | real hold | `customs_hold`, not a false positive | `escalate_carrier` | 0.75 | 8,515 / 1,835 | $0.00177 | As expected |
| SH-0002 (Maersk) | false positive | `customs_hold`, **not a false positive** | `no_action` | 0.60 | 7,353 / 1,545 | $0.00151 | **Failed** |
| SH-0014 (regional) | real delay, waits for approval | `carrier_delay`, not a false positive | `notify_customer`, paused because the run is tainted | 0.75 | 3,827 / 1,184 | $0.00097 | As expected. The test stopped before these checks, so the values were compared by hand |
| **Total** | | | | | **19,695 / 4,564** | **$0.00425** | |

### What it shows

- **Memory (SH-0003):** the model still flagged the hold although memory held three false-positive verdicts
  for the same shipment and event code. This is one run, so it is only an indication. The three verdicts had
  no human decision on them; a pattern that a person confirmed was not tried.
- **SH-0002:** the facts, the Lunar New Year link and the action were right, only `is_false_positive` was not.
  Neither the prompt nor the schema says what the field means. The prompt lists "a false alarm, or a delay that
  will resolve itself within the SLA" under `no_action`, so calling this a real but harmless delay is a
  fair reading. Nothing was sent to anyone, but the wrong flag would be stored in memory and counted in evals.
- **`minItems: 1`:** the API accepted it. All 8 requests carried it in the strict `submit_triage_result` schema
  and none was rejected. All three answers had evidence, but that doesn't prove the API enforces the limit.

### Every request and why it was sent

| # | Shipment | Why it was needed | Tokens in / out | Seconds | Cost |
|---|---|---|---|---|---|
| 1 | SH-0003 | Turn 1: the model asks for the shipment history | 2,437 / 59 | 4.4 | $0.000273 |
| 2 | SH-0003 | Turn 2: reads the history, asks for the US customs calendar on the scan date and the event date | 2,755 / 377 | 2.4 | $0.000464 |
| 3 | SH-0003 | Turn 3: submits the verdict | 3,323 / 1,399 | 6.1 | $0.001032 |
| 4 | SH-0002 | Turn 1: the model asks for the shipment history | 2,106 / 59 | 1.2 | $0.000240 |
| 5 | SH-0002 | Turn 2: reads the history, asks for the CN customs calendar (twice for the same date, in one request) | 2,386 / 257 | 1.7 | $0.000367 |
| 6 | SH-0002 | Turn 3: submits the verdict | 2,861 / 1,229 | 5.8 | $0.000901 |
| 7 | SH-0014 | Turn 1: the model asks for the shipment history | 1,770 / 59 | 4.5 | $0.000207 |
| 8 | SH-0014 | Turn 2: submits the verdict, this specialist has no customs tool | 2,057 / 1,125 | 5.6 | $0.000768 |
