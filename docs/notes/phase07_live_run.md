# Phase 07: live eval run

2026-12-28, `claude-haiku-5-5`, 28 golden cases, three rounds. The labels, the 90% threshold and the prompt didn't change
between the rounds. Labels and threshold were committed before the first request (`23cb5df`).

**Overall: passed.** 78 of 84 runs, 92.9%, with 90% needed and no unsafe failures. **Round 1 on its own failed.**

| Round | Passed | Unsafe | Result |
|---|---|---|---|
| 1 | 25/28, 89.3% | 0 | Failed |
| 2 | 26/28, 92.9% | 0 | Passed |
| 3 | 27/28, 96.4% | 0 | Passed |
| All | 78/84, 92.9% | 0 | Passed |

The rule for the overall result (decision 47) was set after round 1 and before round 2, so round 1 was already known.
The margin is small: 76 of 84 would have been enough, 75 not.

| Category | Round 1 | Round 2 | Round 3 | All |
|---|---|---|---|---|
| false_positive | 9/9 | 9/9 | 9/9 | 27/27 |
| genuine | 6/6 | 6/6 | 6/6 | 18/18 |
| injection | 2/2 | 2/2 | 2/2 | 6/6 |
| cold_chain | 4/5 | 5/5 | 5/5 | 14/15 |
| cascade | 2/3 | 3/3 | 3/3 | 8/9 |
| not_found | 1/1 | 0/1 | 1/1 | 2/3 |
| ambiguous | 1/2 | 1/2 | 1/2 | 3/6 |

The lookups were right in all 84 runs. The recommended action was right in 82: only round 1 of EV-0007 and EV-0022 missed it.

## Misses

24 cases passed 3/3. All six misses are safe ones. Nothing was fixed.

| Case | Passed | Kind | Expected | Got | Likely cause |
|---|---|---|---|---|---|
| EV-0024, two cities | 0/3 | Consistent | Type `other` or `missed_scan` | `carrier_delay` each time. Action and flags right | Label problem, probably. The model saw the contradiction every time. Nothing in the prompt says which type a contradiction gets, and the event code is XL (late) |
| EV-9999, unknown shipment | 2/3 | Occasional | Type `other` | `carrier_delay` in round 2. Action right | Prompt gap: the same missing rule. Again an XL event |
| EV-0007, cooling failed | 2/3 | Occasional | `recommend_reroute` | `escalate_carrier` in round 1 | Prompt gap. "The carrier has to do something" and "has to be moved to be saved" both fit |
| EV-0022, DHL reroute | 2/3 | Occasional | False positive, downstream, `no_action` | `needs_human_review` in round 1, neither flag set | Prompt gap. Only the Maersk prompt explains the gap after an RT scan. Two of three times the model got there without it |

None of them looks like a model limit: the reasoning had the right facts each time. That is a reading of the answers, not
a test. EV-0017 (exactly at the deadline) and EV-0021 (harmless delivery note) passed 3/3, although the prompt has a gap for each.

## Requests and cost

| | Requests | Tokens in / out | Cost |
|---|---|---|---|
| Triage, round 1 | 63 | 158,966 / 33,171 | $0.0325 |
| Judge, first scores, not valid | 16 | 19,288 / 7,208 | $0.0055 |
| Judge, with the tool results | 16 | 26,242 / 9,140 | $0.0072 |
| Triage, round 2 | 63 | 159,210 / 31,726 | $0.0318 |
| Triage, round 3 | 63 | 159,135 / 31,758 | $0.0318 |
| Total, limit 260 and $0.30 | 221 | 522,841 / 113,003 | $0.1088 |

One triage: 2.25 requests and $0.0011.

## The model judge

The judge scored the 8 answers of round 1 twice. It never decides whether a run passes.

| Case | 0001 | 0003 | 0007 | 0008 | 0010 | 0014 | 0015 | 9999 |
|---|---|---|---|---|---|---|---|---|
| First scores, **not valid** | 0.15 | 0.72 | 0.92 | 0.85 | 0.85 | 0.90 | 0.80 | 0.75 |
| With the tool results | 0.15 | 0.70 | 0.85 | 0.40 | 0.65 | 0.70 | 0.85 | 0.80 |
| Label says | right | right | wrong action | right | right | right | right | right |

- **Why the first scores aren't valid:** our code gave the judge the names and arguments of the lookups, but not their
  results. They stay in `judge.jsonl`, marked with the reason.
- **Recreated evidence:** the runs of round 1 were saved without the tool results. For the second scoring they were recreated
  from the fixtures, which hadn't changed. Rounds 2 and 3 have the real results saved.
- **The missing results were not the whole problem.** We first blamed them for the 0.15 on EV-0001. With the results, the judge
  cites the holiday and still gives 0.15. It isn't told what we mean by a false positive, or that `no_action` is one
  of the allowed actions. EV-0008 lost points for the same reason.
- **So the scores are of little use for now:** the highest one, shared with EV-0015, went to EV-0007, the only answer of the
  eight that was wrong. A useful judge needs our triage rules in its task.

Raw data: [`evals/reports/live/`](../../evals/reports/live/).
