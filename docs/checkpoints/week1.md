# Week 1 checkpoint

Curriculum 1.8. Short answers, each with the code or test that backs it.

## Explain the ReAct loop well enough to build it from the raw API

The model reasons, asks for a tool, reads the result and decides again, until it answers. Our code owns the
loop: it runs the tools, sends every result back under the ID of its call, and stops on an answer or a turn
limit. We built it in Python and TypeScript.

Evidence: [`agent.py`](../../weeks/week1/raw_loop/python/agent.py),
[TypeScript version](../../weeks/week1/raw_loop/ts/README.md), [theory notes](../notes/week1_theory.md),
`test_parallel_results_are_paired_with_their_calls` in
[`test_raw_loop.py`](../../tests/unit/test_raw_loop.py).

## Why is an unbounded loop a production risk?

Nothing in the API makes the model stop asking for tools. A tool that keeps failing can keep it going, and
each turn resends the whole history, so every turn costs more than the last while the user waits. It also
has no defined end: no error, no answer, just a bill. A turn limit turns that into `needs_human_review`,
which a person can act on.

Evidence: `test_endless_tool_calls_stop_at_max_turns` in
[`test_raw_loop.py`](../../tests/unit/test_raw_loop.py). The live comparison has a second limit, on
requests: `test_the_request_limit_stops_before_sending` in
[`test_structured.py`](../../tests/unit/test_structured.py).

## What does a framework buy you, and what does it cost in control?

The Agent SDK halved `run_agent` from 53 to 25 lines and took over pairing, compaction and hooks. The whole
file grew from 155 to 308 lines, mostly to lock it down. We also lost sight of some things: a tool in
`allowed_tools` skips our permission callback, and a call to an unknown tool never reaches our hooks.

Evidence: [Build 2 README](../../weeks/week1/sdk_agent/README.md),
[comparison](../comparisons/week1_architecture.md), `test_options_leave_no_way_around_the_callback` in
[`test_sdk_agent.py`](../../tests/unit/test_sdk_agent.py).

## Enforce schema-valid output with strict mode and with instructor

Both paths return the same `TriageResult`. Strict mode stops the model from writing a wrong shape;
`instructor` checks afterwards and asks again. In 20 live answers both were valid 10 out of 10 times, with
no retries and no text replies. Pydantic checks both, because strict mode ignores limits such as the
confidence range.

Evidence: [results](../../weeks/week1/structured/README.md), `test_both_paths_return_the_scripted_result`
and `test_strict_hands_a_bad_reply_to_a_person_without_a_retry` in
[`test_structured.py`](../../tests/unit/test_structured.py),
[`test_strict_schema.py`](../../tests/schema/test_strict_schema.py).

## When would I not use a framework?

When the job is one model call or a short loop with a few read-only tools. Our triage step is that: about
three requests and two tools, and the loop is 53 lines we can read, test offline and debug. A framework
would add dependencies and hidden behaviour without removing a problem we have.

I would switch when the list of things to build ourselves gets long: state that survives a restart, a wait
of hours for approval, or branches that must be guaranteed by code. The capstone needs all three, so it
uses LangGraph. "We might need it later" is not a reason, because the tools and schemas are separate from
the loop and move over unchanged.

Evidence: [Build 1, what is still missing](../../weeks/week1/raw_loop/README.md#what-is-still-missing),
[comparison](../comparisons/week1_architecture.md).
