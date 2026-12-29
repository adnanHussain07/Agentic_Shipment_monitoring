# Week 3 checkpoint

Curriculum 3.8. Short answers, each with the code or test that backs it.

## Evals that catch a wrong process behind a right answer

Every golden case lists the lookups a run must make, in order. A run that gives the right action without reading the history fails. So does one
that checks the calendar in the same reply, before it has read the history.

The final result alone can hide a problem as well. Since our code corrects unsafe answers, the evals score the model's own answer separately:

| Final live run, 3 rounds of 33 cases | Right | Unsafe |
|---|---|---|
| Final result | 96/99 | 1 |
| The model's own answer | 90/93, it wasn't asked in 6 runs | 1 |

**The run failed**, because one unsafe recommendation is enough. In one round of EV-0032 the model recommended a needless reroute. It
waited for approval and nothing was carried out. It is an open finding.

Evidence: [`evals/scoring.py`](../../evals/scoring.py), [`evals/`](../../evals/README.md),
[results](../../evals/reports/phase09/final/report.json).

## Finding a bug from the trace alone

A planted bug three steps deep sent the wrong country to the calendar. Two readers without access to the code found it from the trace, the second
one down to the exact step. Now such a result is rejected before the model sees it.

Evidence: [`trace_debugging.md`](../trace_debugging.md), [`test_trace_demo.py`](../../tests/unit/test_trace_demo.py).

## A security review with specific mitigations

[`SECURITY_REVIEW.md`](../../SECURITY_REVIEW.md) maps every tool against the lethal trifecta and lists 15 findings.

- **SDK subagents inherit the parent's permissions:** no `bypassPermissions`, a tool list per subagent, and a hook plus a callback that share one
  table. Checked in a live session.
- **What surprised us:** the injection gate caught 3 of 12 attacks. The controls that don't look at the text, such as approval and comparing a
  dismissal with the data, stopped all 12 even when a scripted model obeyed every note.
- **Still open:** the reroute in EV-0032, three attack styles that are untested, and the approver's name isn't checked.
