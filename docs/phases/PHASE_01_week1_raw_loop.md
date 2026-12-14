# Phase 01 — Week 1, Build 1: raw agent loop from scratch

**Curriculum:** 1.1, 1.2, 1.3 · **Spec:** §3, §4, §5

## Goal
Implement the ReAct loop directly on the Anthropic Messages API with **no agent framework**,
so the rough edges are felt first-hand (tool_use_id pairing, unbounded loops).

## Tasks
1. `weeks/week1/raw_loop/python/agent.py`
   - `run_agent(event: ExceptionEvent, max_turns: int = 8) -> str | NeedsHumanReview`.
   - Implement TODOs 1–4 from curriculum 1.3 exactly: append assistant content, execute every
     `tool_use` block via `DISPATCH`, return `tool_result` blocks **keyed by `tool_use_id` in the
     same order**, return final text, return a `needs_human_review` sentinel when `max_turns` is hit.
   - Tool exceptions become `tool_result` with `is_error: true` and a `ToolError` body — never crash the loop.
   - Log every turn (role, stop_reason, tool names, tokens) to `data/week1_raw_loop.jsonl`.
   - CLI: `uv run python -m weeks.week1.raw_loop.python.agent --shipment SH-0003` (or an equivalent
     entry point that works on Windows).
2. Implement `check_customs_calendar` against the fixture (it was a stub in the curriculum) —
   it already lives in `shipdesk_core.tools`; the week build must import it, not redefine it.
3. **Prove the two lessons with tests** (`tests/unit/test_raw_loop.py`, mock mode):
   - a mock script that returns two parallel `tool_use` blocks → results are paired correctly;
   - a mock script that never stops calling tools → loop returns `needs_human_review` at `max_turns`;
   - a mis-ordered/missing tool_result is rejected by a validation helper you write
     (simulates the API error without spending tokens).
4. **TypeScript parity (optional but recommended, curriculum 1.3b):** `weeks/week1/raw_loop/ts/`
   with `agent.ts`, `tools.ts`, `package.json` using `@anthropic-ai/sdk`, reading the same
   `fixtures/` files. Keep it to the loop only. Add a `README.md` with how to run (`npx tsx agent.ts`).
5. `weeks/week1/raw_loop/README.md` — what the loop does, how to run (mock + live), the two
   lessons in your own words with links to the tests that prove them.
6. `docs/notes/week1_theory.md` — 1-page summary of 1.1: the loop, ReAct, and the three
   architectural questions (state, who decides next, durability) with a one-line answer for the raw loop.

## Acceptance
```
uv run poe check
LLM_MODE=mock  -> run the CLI on SH-0001 and SH-0003, both produce a final answer
LLM_MODE=live  -> (if key present) one real run succeeds; paste token usage into PROGRESS "Measured numbers"
```
(On Windows cmd use `set LLM_MODE=mock` before the command; document both forms in the README.)

## Update
`docs/PROGRESS.md` rows 1.1, 1.3a, 1.3b, phase 01.

## Commit
`feat(week1): raw anthropic agent loop with turn budget and tool_use pairing tests`
