# Phase 03 — Week 1: structured outputs + Week 1 write-ups + checkpoint

**Curriculum:** 1.5, 1.6, 1.7, 1.8 · **Spec:** §3

## Goal
Make the triage output something code can trust, compare two ways of doing it, and close Week 1
with the comparison, industry and checkpoint write-ups.

## Tasks
1. `weeks/week1/structured/` — two paths producing `TriageResult` (from `shipdesk_core`):
   - **Path A — native strict tool use:** a `submit_triage_result` tool whose `input_schema` is
     generated from `TriageResult`, `strict: true`, forced via `tool_choice`, then
     `TriageResult.model_validate(...)`. Verify the current parameter names for strict tool use
     and for `output_config`/structured outputs in the Anthropic docs before writing code.
   - **Path B — instructor:** patched client, `response_model=TriageResult`, retry on validation error.
   - Same evidence-gathering loop from Build 1 runs first; only the final answer differs.
2. **Malformed input experiment:** run both paths on an unknown shipment ID and on an ambiguous
   case. Record: schema validity, content correctness, retries, latency (p50 of ≥5 runs if live).
   Save raw results to `weeks/week1/structured/results/*.json`.
3. `weeks/week1/structured/README.md` — results table + **which path you'd pick for a 20+ tool
   production surface and why** (retry cost, grammar-compile latency across many schemas,
   cross-language schema reuse). Note the curriculum's point: strict mode fixes shape, not meaning.
4. `docs/comparisons/week1_architecture.md` — reproduce the 1.6 table (raw loop, Claude Agent SDK,
   LangGraph, CrewAI, MAF) and add a column/notes from **your own** Build 1 vs Build 2 experience.
   Check the maturity claims are still current (fetch release notes) and date them.
5. `docs/industry_variations.md` — section "Week 1": retail, manufacturing, supply-chain NL-to-SQL
   reframings of the triage agent (tool names, false-positive risk, why NL-to-SQL should emit a
   validated query-plan object).
6. `docs/checkpoints/week1.md` — answer each 1.8 checkpoint item in 2–4 sentences with links to
   code/tests as evidence, incl. "why an unbounded loop is a production risk" and "when I would not
   use a framework".
7. Tests: both paths return a valid `TriageResult` in mock mode; schema-generation test asserts the
   generated JSON Schema is accepted by the strict-mode validator rules you documented.

## Acceptance
```
uv run poe check
git tag week1-done   (after review)
```

## Update
`docs/PROGRESS.md` rows 1.5–1.8, measured numbers, README curriculum map statuses for Week 1.

## Commit
`feat(week1): strict tool use vs instructor structured outputs + week1 write-ups`
