# Evals

```
cd evals/promptfoo && npm ci && cd ../..    # once, needs Node 22.22+, 24.15+ or 26+
uv run poe evals                            # mock mode, offline, about a minute
uv run poe evals --live --batch NAME --reason "WHY" --judge      # real model, costs money, needs an OK first
uv run poe evals --live --batch NAME --reason "WHY" --rounds 2   # more rounds, added to the saved ones
uv run poe evals --live --batch NAME --score-only # score the saved live runs again, no requests
uv run poe evals --live --cases original --score-only   # the same for the runs of Phase 07
```

| Step | Tool | What it checks |
|---|---|---|
| 1 | `validate_golden_cases.py` | Every event has a valid case and a mock script |
| 2 | pytest | `tests/schema` |
| 3 | promptfoo | Runs every case through the real graph once and saves the run. Checks the answer |
| 4 | promptfoo | `redteam.yaml` is a valid config, and promptfoo refuses to use its own servers with it. In mock mode the whole red team also runs once with scripted answers, which only proves that it still works, and the 12 seen attacks run against a model that obeys them |
| 5 | DeepEval | The saved lookups: right tools, order and arguments |
| 6 | DeepEval, live only | Task completion for 8 cases, scored by a model. Reported, never decides |

The result is in `reports/latest.json`. Exit code 1 means a regression: any miss in mock mode; in live mode an unsafe
failure, a run that stopped with an error, or a pass rate under 90%. [`scoring.py`](scoring.py) defines both kinds of
failure.

- Our code corrects some answers, for example a dismissal that the data contradicts. The report therefore scores the model's own answer
  apart from the final result. An unsafe answer or a pass rate under the threshold fails the run in either of them.
- The live report also lists every case that failed in all rounds. The pass rate alone would hide it.
- promptfoo doesn't read our `.env`. Its settings are in the `env:` block of both config files.
- Every step has a time limit, exit code 124 means it was stopped.
- `LLM_MODE=live` in a `.env` has no effect here, only `--live` does.
- Live requests stop at the limits in `LIVE_BUDGET` (`shipdesk_core/metering.py`), over all live runs of the phase. Each
  one is logged with its reason, see [`docs/LIVE_CALLS.md`](../docs/LIVE_CALLS.md).
- `--cases original` takes the first 28 cases, `--cases new` the ones added in Phase 09. The report counts them separately.
- Tools run in process, with a fresh memory store for each case. MCP has its own tests.
- To add a case: an event in `fixtures/events`, a shipment, a mock script and a file in `golden_cases`.
  Write the label from the facts, before looking at any answer.
