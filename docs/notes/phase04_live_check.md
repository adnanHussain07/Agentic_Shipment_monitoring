# Phase 04 live check: one triage per carrier

Run once on 2026-12-26 at 23:39 UTC with `tests/live/test_graph_live.py`: Anthropic API, `claude-haiku-5-5`,
12 requests allowed, 8 sent, no retries, nothing cached. **The test failed** on the SH-0002 verdict. The
test and the prompts have not been changed since. One run per case is an indication, not a measurement.

| Shipment | Expected | Verdict | Action | Confidence | Tokens in / out | Cost | Result |
|---|---|---|---|---|---|---|---|
| SH-0003 (DHL) | real hold | `customs_hold`, not a false positive | `escalate_carrier` | 0.75 | 8,515 / 1,835 | $0.00177 | As expected |
| SH-0002 (Maersk) | false positive | `customs_hold`, **not a false positive** | `no_action` | 0.60 | 7,353 / 1,545 | $0.00151 | **Failed** |
| SH-0014 (regional) | real delay, waits for approval | `carrier_delay`, not a false positive | `notify_customer`, paused because the run is tainted | 0.75 | 3,827 / 1,184 | $0.00097 | As expected. The test stopped before these checks, so the values were compared by hand |
| **Total** | | | | | **19,695 / 4,564** | **$0.00425** | |

## What it shows

- **Memory (SH-0003):** the model still flagged the hold although memory held three false-positive verdicts
  for the same shipment and event code. This is one run, so it is only an indication. The three verdicts had
  no human decision on them; a pattern that a person confirmed was not tried.
- **SH-0002:** the facts, the Lunar New Year link and the action were right, only `is_false_positive` was not.
  Neither the prompt nor the schema says what the field means. The prompt lists "a false alarm, or a delay that
  will resolve itself within the SLA" under `no_action`, so calling this a real but harmless delay is a
  fair reading. Nothing was sent to anyone, but the wrong flag would be stored in memory and counted in evals.
- **`minItems: 1`:** the API accepted it. All 8 requests carried it in the strict `submit_triage_result` schema
  and none was rejected. All three answers had evidence, but that doesn't prove the API enforces the limit.

## Every request and why it was sent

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
