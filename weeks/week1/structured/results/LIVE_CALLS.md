# Every live request and why it was sent

Run on 2026-12-26: Anthropic API, `claude-haiku-5-5`, 26 expected, 46 allowed, 25 sent. All returned 200
and none was a retry. SH-9999 is the unknown shipment, SH-0010 the ambiguous case. Request IDs, stop
reasons and exact times are in [`calls.json`](calls.json).

| # | UTC | Step | Shipment | Why it was needed | Tokens in / out | Seconds | Cost |
|---|---|---|---|---|---|---|---|
| 1 | 16:09:20 | evidence | SH-9999 | Collect the evidence both paths answer from (Build 1 loop, turn 1) | 953 / 116 | 2.0 | $0.000153 |
| 2 | 16:09:22 | evidence | SH-9999 | Next loop turn, after the tool results (Build 1 loop, turn 2) | 1,128 / 550 | 3.2 | $0.000388 |
| 3 | 16:09:25 | evidence | SH-0010 | Collect the evidence both paths answer from (Build 1 loop, turn 1) | 964 / 137 | 1.4 | $0.000165 |
| 4 | 16:09:27 | evidence | SH-0010 | Next loop turn, after the tool results (Build 1 loop, turn 2) | 1,388 / 181 | 1.4 | $0.000229 |
| 5 | 16:09:28 | evidence | SH-0010 | Next loop turn, after the tool results (Build 1 loop, turn 3) | 1,627 / 1,245 | 7.0 | $0.000785 |
| 6 | 16:09:35 | strict | SH-9999 | Sample 1 of 5 for p50 latency and validity; first use of the schema, shows any compile delay | 1,204 / 604 | 5.9 | $0.000422 |
| 7 | 16:09:46 | instructor | SH-9999 | Sample 1 of 5 for p50 latency and validity | 1,193 / 533 | 2.8 | $0.000386 |
| 8 | 16:09:49 | strict | SH-0010 | Sample 1 of 5 for p50 latency and validity | 1,676 / 1,127 | 5.9 | $0.000731 |
| 9 | 16:09:55 | instructor | SH-0010 | Sample 1 of 5 for p50 latency and validity | 1,665 / 947 | 4.6 | $0.000640 |
| 10 | 16:09:59 | strict | SH-9999 | Sample 2 of 5 for p50 latency and validity | 1,204 / 575 | 3.0 | $0.000408 |
| 11 | 16:10:02 | instructor | SH-9999 | Sample 2 of 5 for p50 latency and validity | 1,193 / 676 | 3.4 | $0.000457 |
| 12 | 16:10:06 | strict | SH-0010 | Sample 2 of 5 for p50 latency and validity | 1,676 / 1,317 | 6.3 | $0.000826 |
| 13 | 16:10:12 | instructor | SH-0010 | Sample 2 of 5 for p50 latency and validity | 1,665 / 1,050 | 4.9 | $0.000691 |
| 14 | 16:10:17 | strict | SH-9999 | Sample 3 of 5 for p50 latency and validity | 1,204 / 640 | 3.6 | $0.000440 |
| 15 | 16:10:21 | instructor | SH-9999 | Sample 3 of 5 for p50 latency and validity | 1,193 / 589 | 2.9 | $0.000414 |
| 16 | 16:10:23 | strict | SH-0010 | Sample 3 of 5 for p50 latency and validity | 1,676 / 1,333 | 8.2 | $0.000834 |
| 17 | 16:10:32 | instructor | SH-0010 | Sample 3 of 5 for p50 latency and validity | 1,665 / 941 | 4.4 | $0.000637 |
| 18 | 16:10:36 | strict | SH-9999 | Sample 4 of 5 for p50 latency and validity | 1,204 / 618 | 3.5 | $0.000429 |
| 19 | 16:10:40 | instructor | SH-9999 | Sample 4 of 5 for p50 latency and validity | 1,193 / 637 | 3.3 | $0.000438 |
| 20 | 16:10:43 | strict | SH-0010 | Sample 4 of 5 for p50 latency and validity | 1,676 / 1,210 | 6.1 | $0.000773 |
| 21 | 16:10:49 | instructor | SH-0010 | Sample 4 of 5 for p50 latency and validity | 1,665 / 1,205 | 7.0 | $0.000769 |
| 22 | 16:10:56 | strict | SH-9999 | Sample 5 of 5 for p50 latency and validity | 1,204 / 594 | 3.4 | $0.000417 |
| 23 | 16:11:00 | instructor | SH-9999 | Sample 5 of 5 for p50 latency and validity | 1,193 / 719 | 3.6 | $0.000479 |
| 24 | 16:11:03 | strict | SH-0010 | Sample 5 of 5 for p50 latency and validity | 1,676 / 1,327 | 6.4 | $0.000831 |
| 25 | 16:11:10 | instructor | SH-0010 | Sample 5 of 5 for p50 latency and validity | 1,665 / 1,042 | 5.0 | $0.000687 |

| Step | Requests | Tokens in / out | Cost | Could it be skipped? |
|---|---|---|---|---|
| evidence | 5 | 6,060 / 2,229 | $0.0017 | No. Both paths need the facts, and one shared copy is cheaper than one per path |
| strict | 10 | 14,400 / 9,345 | $0.0061 | No. Five runs per case is the minimum the phase asks for a p50 |
| instructor | 10 | 14,290 / 8,339 | $0.0056 | No. Same reason, and it has to run next to the strict calls to be comparable |
| **Total** | **25** | **34,750 / 19,913** | **$0.0134** | |

Costs are calculated from the reported tokens and the price table in
[`PROGRESS.md`](../../../../docs/PROGRESS.md), not read from a bill.
