# Eval and tracing tools

Curriculum 3.6. Prices checked on the vendors' pages on 2026-12-28. We used promptfoo, DeepEval and Langfuse. LangSmith is judged from its
documentation only.

| | promptfoo | DeepEval | Langfuse | LangSmith |
|---|---|---|---|---|
| **For** | Regression cases, red team | Checks of the path a run took | Traces | Traces and evals around LangGraph |
| **Price** | Open source, free | Open source, free | Hobby free (50,000 units), Core $29, Pro $199, Enterprise $2,499 a month. Self-hosting is free | Free up to 5,000 traces, Plus $39 per person a month |
| **Fits in** | YAML, needs Node | pytest | OpenTelemetry | Own tracing, OpenTelemetry possible |
| **What we ran** | 33 golden cases, wrote 12 red-team attacks | Tool order of all cases, 8 cases with a judge | Traces of mock and live runs | – |

## What we found

- **promptfoo** starts our Python code without trouble, and a case is quick to add. Its red team needs more care. Several plugins only work on
  promptfoo's own servers, and by default the attacks are written there. With its servers off, only our own plugins were useful. It also
  can't compare a run with and without a control, so we wrote that part ourselves.
- **DeepEval** is good at the question "did it look things up in the right order". The judge only became useful after we gave it our own
  definitions of the actions.
- **Langfuse** reads our OpenTelemetry spans directly. A reader found a planted bug from the trace alone
  ([`trace_debugging.md`](../trace_debugging.md)).
- **Our own scorer decides, not a tool.** One function says what is unsafe, and promptfoo, DeepEval and the report all use it. Otherwise the
  tools could disagree about the same run.

## Recommendation

Keep all three, each for one job: promptfoo as the gate in CI, DeepEval for the path, Langfuse for traces. LangSmith is worth a look for a team
that already runs everything on LangGraph and wants one product, at the price of a per-person fee.
