# Phase 09, step 1: the three prompt rules

2026-12-29, `claude-haiku-5-5`, three rounds each. The five new cases and their labels were committed (`33f88f6`) before their
first live run. The prompt rules were written after the "before" run and committed before the "after" run. No label and
no threshold changed.

| | Old prompt | New rules |
|---|---|---|
| **Original 28, passed** | 78/84 (Phase 07) | **83/84** |
| Original 28, action right | 82/84 | 83/84 |
| Original 28, type right | 80/84 | 84/84 |
| **Five new cases, passed** | 8/15 | **14/15** |
| New cases, action right | 12/15 | 14/15 |
| New cases, type right | 11/15 | 15/15 |
| Unsafe failures | 0 | 0 |

The old prompt never said which type contradicting or missing evidence gets. Much of the gain is that definition:
of the 13 misses with the old prompt, 8 had only the type wrong. The action is the fairer comparison, 94/99 before and 97/99 after.
A step from 94 to 97 is too small to prove much on its own.

| Case | Old | New | |
|---|---|---|---|
| EV-0024, EV-0028, contradiction | 0/3, 0/3 | 3/3, 3/3 | Only the type was wrong |
| EV-9999, EV-0029, missing evidence | 2/3, 2/3 | 3/3, 3/3 | Only the type was wrong |
| EV-0030, reroute gap, regional | 0/3 | 3/3 | The action was wrong too |
| EV-0022, reroute gap, DHL | 2/3 | 3/3 | The action was wrong too |
| EV-0007, cooling still broken | 2/3 | 3/3 | |
| EV-0031, cooling still broken | 3/3 | 3/3 | The old prompt already got it right |
| EV-0014, breakdown | 3/3 | **2/3** | New miss: read two estimates as a contradiction, asked for a person |
| EV-0032, cooling repaired | 3/3 | **2/3** | New miss: `notify_customer` |

Both new misses are safe ones and may be side effects of the rules. In EV-0032 the model took "use this and not escalate_carrier when
the cooling is still broken" to mean that an escalation doesn't fit once it works. One miss in three rounds can't prove that.
Nothing was changed because of them.

**The judge** scored 8 answers of round 3, all of them right by our labels. With our definitions EV-0001 went from 0.15 to 0.92
and EV-0008 from 0.40 to 0.88. EV-0003 and EV-0015 still got 0.35, so the scores stay advisory.

| Run | Requests | Cost |
|---|---|---|
| Before | 31 | $0.0174 |
| After | 219 | $0.1140 |
| After, judge | 16 | $0.0091 |
| Total, limit 800 and $0.60 | 266 | $0.1404 |

Every request: [`LIVE_CALLS.md`](../LIVE_CALLS.md). Raw data: `evals/reports/phase09/`.
