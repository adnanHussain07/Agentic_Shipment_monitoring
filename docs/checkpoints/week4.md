# Week 4 checkpoint

Curriculum 4.6. Short answers, each with its evidence. This is a self-check, nobody else has reviewed it.

| You can… | Evidence |
|---|---|
| **Build an agent from zero, without a framework** | A loop of 155 lines in [Python](../../weeks/week1/raw_loop/python/agent.py), run live, and the same loop in [TypeScript](../../weeks/week1/raw_loop/ts/README.md), run in mock mode only |
| **Choose between frameworks with your own data** | Three built and measured, five live runs each: [framework](../comparisons/decision_framework.md). **Gap:** Microsoft Agent Framework was only read about |
| **Build and secure an MCP server for several clients** | Inspector, Claude Code and Claude Desktop [pass](../mcp_client_tests.md). A message needs a token for one use and a recorded approval |
| **Write evals that catch a bad process** | The lookups are scored too, so a right answer without evidence fails: [`scoring.py`](../../evals/scoring.py) |
| **Debug from a trace alone** | Two readers without the code [found a planted bug](../trace_debugging.md), the second one down to the step |
| **Write a real security review** | [17 findings](../../SECURITY_REVIEW.md), each with a status. 12 attacks, none unsafe. **Gap:** 8 more were never tested |
| **Ship through a pipeline that gates on evals** | Seven jobs per pull request, all green on GitHub on 2026-12-30. One broken case turns it red. **Gap:** `main` isn't protected yet, so red doesn't block a merge |

## The capstone

`uv run python -m scripts.verify_capstone` checks the eight requirements of 4.4 on the running containers, in about a minute. **7 of 8 pass.** Number 6 fails
until `main` is protected on GitHub ([how](../../infra/RUNBOOK.md#protect-main)).

## What we learned

- **The design protected us, not the filter.** The filter caught 3 of 12 attacks. Approvals and checks against the data stopped all of them.
- **One unsafe answer in 99 is a result, not noise.** The final live run counts as failed, and the README says so.
- **"Persisted" has to be tested.** One framework lost an approved action after a crash and ran another one twice.
- **Our own review found what the tests didn't.** One bad event could block every event behind it, although a comment in the code said it couldn't
  ([review](../reviews/phase_09-12.md)).
- **Measure before you optimise.** Lookups side by side sounded good and made our fast tools slower. Caching was the easy win, 39%.
