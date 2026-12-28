# Build 1: raw agent loop

Curriculum 1.3. A shipment-exception agent written directly on the Anthropic Messages API, with no
agent framework. The [TypeScript version](ts/README.md) is the same loop without the turn log.

## What the loop does

1. Send the event, the system prompt and the two read-only tools to the model.
2. If the model asks for tools, run each call and send all results back in one message.
3. Repeat until the model answers, or until `max_turns` is used up.

`run_agent` returns the answer as text, or a `NeedsHumanReview` object when there is no answer to
trust: the turn budget ran out, or the model refused, got cut off or returned nothing.

The tools, schemas and model client come from `shipdesk_core`. Only the loop lives here, in
[`python/agent.py`](python/agent.py).

## Run it

Run these from the repo root. Mock mode is free and needs no key.

| Shell | Command |
|---|---|
| cmd | `set LLM_MODE=mock` |
| PowerShell | `$env:LLM_MODE = "mock"` |
| bash | `export LLM_MODE=mock` |

Then:

```
uv run python -m weeks.week1.raw_loop.python.agent --shipment SH-0001
uv run python -m weeks.week1.raw_loop.python.agent --shipment SH-0003
```

Add `--max-turns 1` to see the human-review result.

For a live run, put `ANTHROPIC_API_KEY` in `.env` and set `LLM_MODE` to `live` the same way. This
calls a real model, costs money and needs `--reason "why it is necessary"`. A blank `ANTHROPIC_API_KEY` in the shell does not switch the key
in `.env` off; use `LLM_MODE=mock` for that.

Each turn adds a line to `data/week1_raw_loop.jsonl` with the stop reason, tool names and token
counts, the provider and the model. Message text is left out, so no customer data ends up in the log. The `mode` field tells mock
token counts (made up) from live ones.

## Lesson 1: every tool call needs its own result

The model can ask for several tools in one turn. Each result has to carry the ID of the call it
answers, and no call may be left without a result, or the API rejects the next request. A worse bug
is one the API can't see: the IDs are right but the contents are swapped, so the model reasons about
the wrong country.

The loop builds results in the same order as the calls, and `check_tool_results` checks them before
they are sent. The curriculum says the API requires that order. The current docs only require
matching IDs, with results placed before any text. We keep the stricter rule because it's easy to
follow and makes mistakes obvious.

Proof in [`test_raw_loop.py`](../../../tests/unit/test_raw_loop.py):
`test_parallel_results_are_paired_with_their_calls` and `test_bad_pairing_is_rejected`.

## Lesson 2: a loop needs a budget

Nothing in the API makes a model stop calling tools. A vague prompt or a tool that keeps failing can
keep it going, and every turn resends the whole history, so each one costs more than the last. The
turn budget turns that into a clear result that a person can pick up.

Proof: `test_endless_tool_calls_stop_at_max_turns`, plus
`test_an_answer_on_the_last_allowed_turn_still_counts` for the edge of the budget.

## What is still missing

- The answer is plain text, so nothing guarantees its fields. The
  [structured output build](../structured/README.md) fixes that.
- The history lives in memory. A crash loses the run. Phase 04 adds checkpoints.
- The prompt tells the model to ignore instructions in carrier notes, but nothing enforces it.
  Phases 04 and 09 add the checks in code.
