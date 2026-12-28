# Structured output: strict tool use vs instructor

Curriculum 1.5. [Build 1](../raw_loop/README.md) ends in plain text that code can't rely on. Here the same
evidence turns into a `TriageResult` in two ways:

| | Path A: strict tool use | Path B: `instructor` |
|---|---|---|
| Code | [`strict_path.py`](strict_path.py) | [`instructor_path.py`](instructor_path.py) |
| Who guarantees the shape | The API. It compiles the schema into a grammar, so the model can't write anything else | Pydantic, after the reply has arrived |
| When a reply is wrong | `NeedsHumanReview`, no retry | Up to 2 retries with the validation error, then `NeedsHumanReview` |
| Works with | Anthropic models with strict tools; here `LLM_PROVIDER=anthropic` only | Many providers |

## Run it

```
uv run python -m weeks.week1.structured.experiment
```

Mock mode is free and writes to `data/`. A live run needs `LLM_MODE=live` and `--confirm-spend`; it prints
the model and the number of requests first and stops at a fixed limit. `--rescore` applies the content
checks to the saved live answers again, without any request.

## How the comparison is kept fair

- The Build 1 loop gathers the evidence once per case. Both paths get it in a new conversation, so they
  answer from the same facts.
- Both requests have the same prompt, model and `tool_choice`. Only the tool differs
  (`test_the_paths_differ_only_in_the_tool`).
- The paths take turns, so a slow minute on the server affects both.
- The accepted actions were defined in `CASES` before the first live run. The checks on exception type,
  confidence and empty evidence were added after it, and the saved answers were scored again.

## Results

These numbers are from before Phase 04. Since then the prompt has a legend for the event codes and definitions of
`is_false_positive` and of conflicting evidence, the shipment history has `sla_deadline`, and `evidence` needs at
least one entry on both paths. A run today would send slightly more tokens and could no longer return an empty
`evidence` list.

Live run on 2026-12-26, `claude-haiku-5-5`, 5 runs per case and path, `anthropic` 2.20.0, `instructor` 1.18.0.

| Case | Path | Valid schema | Correct content | Replied in text | Needed a retry | p50 (min to max) | Mean tokens in / out | Cost per answer |
|---|---|---|---|---|---|---|---|---|
| SH-9999, unknown ID | strict | 5/5 | 5/5 | 0/5 | none by design | 3.5 s (3.0 to 5.9) | 1,204 / 606 | $0.00042 |
| SH-9999, unknown ID | instructor | 5/5 | 4/5 | 0/5 | 0/5 | 3.5 s (2.9 to 7.8) | 1,193 / 631 | $0.00043 |
| SH-0010, ambiguous | strict | 5/5 | 5/5 | 0/5 | none by design | 6.3 s (5.9 to 8.2) | 1,676 / 1,263 | $0.00080 |
| SH-0010, ambiguous | instructor | 5/5 | 3/5 | 0/5 | 0/5 | 4.9 s (4.4 to 7.1) | 1,665 / 1,037 | $0.00068 |

**Replied in text: strict 0 of 10, instructor 0 of 10. Needed a retry: instructor 0 of 10.** The whole run
took 25 requests and cost $0.0134. [Every request and its reason](results/LIVE_CALLS.md) is listed, and the
raw data is in [`runs.json`](results/runs.json) and [`calls.json`](results/calls.json).

What the table doesn't show:

- **`instructor` returned an empty `evidence` list in 3 of 10 runs, strict in none.** All 20 answers passed
  validation, so only the content check counts these three as wrong. `evidence` has a default, so Pydantic's own schema marks it optional. Our strict schema makes
  every field required. The likely cause is that flag, not strict mode itself: a plain tool with all fields
  required might do as well. We didn't test that.
- **Speed per token depends on the case.** On SH-0010 both were close: 192 tokens per second for strict,
  200 for `instructor`. Strict wrote about 22% more tokens, which explains most of the gap. On SH-9999
  strict was slower: 156 against 197, or 180 without its slow first call. Five runs are too few for a rule.
- **The first strict call took 5.9 s**, against 3.0 to 3.6 s for the same case later. That fits a grammar
  being compiled on first use, but it is one sample.
- **The first `instructor` call took 7.8 s, of which the API took 2.8 s.** The rest was `instructor`
  loading on our side. A long-running service pays that once.

## Strict fixes the shape, not the meaning

The unknown shipment shows it. The model can't say "I don't know" outside the schema, so it fills in every
field: `other`, `needs_human_review`, confidence 0.1 to 0.2. That is a good answer, but only because the
content is right. A made-up customs hold would have passed the same schema.

- `content_problems` in [`experiment.py`](experiment.py) checks the content separately
  (`test_a_made_up_answer_for_the_unknown_shipment_is_caught`). Phase 07 does this properly with evals.
- Strict mode doesn't cover the whole schema either. The API rejects `minimum` and `maximum`, and accepts
  `maxLength` without enforcing it. A confidence of 7 is possible, so Pydantic still checks every reply.

## No live retries, so the failures are tested offline

Neither hard case made the model produce a bad reply. The retry behaviour below comes from tests with
scripted replies, not from the live run.

| Bad reply | Strict | `instructor` |
|---|---|---|
| Confidence out of range | Human review, 1 request | Asks again with the error, 3 requests at most |
| Text, no tool call | Human review, 1 request | Asks again, 3 requests at most |
| Cut off at `max_tokens` | Human review, 1 request | Human review, 1 request |
| Refusal in text | Human review, 1 request | **Asks again twice**, then human review |
| Refusal that still holds a full tool call | Human review, 1 request | `instructor` accepts it. We check the stop reason ourselves: human review, 1 request |
| API error such as 529 | Raised | Raised. `instructor` wraps it as "retries exhausted"; we unwrap it so an outage doesn't look like a bad answer |

## Which path for 20 or more tools?

**Strict tool use for the few tools where a malformed input does damage, plain tools for the rest, and
Pydantic behind all of them.** For us that means the submit tool. Lookups already return a `ToolError` the
model can fix.

| Question | What it means with 20+ tools |
|---|---|
| **Retry cost** | A retry is a full extra request that also resends the bad answer. At our numbers that adds at least 3 to 6 seconds and doubles the cost of the final step. Strict removes most shape errors, so it rarely comes up |
| **Grammar compile time** | Each new set of strict tools is compiled on first use and cached for 24 hours after the last use. Changing one tool compiles the set again. A small, stable set of strict tools keeps that rare |
| **Hard limits** | Haiku 5.5 takes at most 20 strict tools and 24 optional parameters per request. "Make everything strict" fails outright at 21 tools. Models after 5.5 allow 256 strict tools, but the compiled size is still limited, so the advice stays the same |
| **Reuse across languages** | `strict_schema()` produces plain JSON Schema, so a TypeScript or Go service can send the same file. `instructor` has versions for other languages, but each one needs its own model definition |

`instructor` is the better choice when the same code must run on several providers, or when a rule can't be
written as a schema (one field depending on another) and the model could fix it once told. It is less
suited to an agent loop: it replaces the tool list with its own single tool, so it only fits the last step.

## Notes on the APIs

- **`tool_choice` is `auto`, not forced.** Haiku 5.5 accepts a forced choice, but Sonnet and Opus 5.5 and
  5.6 answer it with a 400, according to the docs. `instructor` 1.18.0 still forces it for the 5.6 models, so we set it ourselves.
- **The SDK has `transform_schema`, but it moves `pattern` into the description.** Strict tools support
  `pattern`, so our [`strict.py`](../../../packages/core/src/shipdesk_core/strict.py) keeps it and the ID format stays enforced.
- **Mock mode uses a real client.** `instructor` refuses our mock, so `offline_client()` in
  `shipdesk_core` puts the scripted answers behind `httpx2.MockTransport`. It has to be `httpx2`: the SDK
  no longer accepts `httpx` clients.
- **`instructor` returns its own subclass of `TriageResult`.** We convert it back, so both paths return the
  same type.

Tests: [`test_structured.py`](../../../tests/unit/test_structured.py) and
[`test_strict_schema.py`](../../../tests/schema/test_strict_schema.py).
