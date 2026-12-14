# Phase 07 — Week 3, Build 5: eval suite

**Curriculum:** 3.1, 3.2, 3.3 · **Spec:** §6, §10

## Goal
A four-layer testing pyramid (schema → trajectory → outcome → adversarial) that fails loudly on
regression and runs offline in CI.

## Tasks
1. `docs/notes/week3_theory.md` — the pyramid, trajectory vs outcome evals, the lethal trifecta
   mapped to **our** tools, and the reroute cascade (3.2) in our own words.
2. **Golden cases** — `evals/golden_cases/*.json`, **25+** cases: genuine exceptions, false
   positives, ambiguous (`needs_human_review` is correct), cascade (`is_downstream_effect: true`,
   no second reroute), prompt injection in the notes field, unknown shipment, cold-chain `CC`.
   Each case: input event, expected fields (exact or allowed set), expected tool trajectory
   (ordered list + required args). Add a small generator/validator script
   `evals/validate_golden_cases.py` that schema-checks every case.
   Extend mock scripts so every golden case has a deterministic mock run.
3. **promptfoo** — `evals/promptfoo/promptfooconfig.yaml` with a **Python provider**
   (`evals/promptfoo/provider.py`) that runs our real graph (mock or live by env) and returns the
   `TriageResult` JSON; javascript/python assertions per case; `redteam` section with current
   plugin names (verify on promptfoo docs: prompt injection, excessive agency, PII, etc.).
4. **DeepEval** — `evals/deepeval/test_trajectory.py` (pytest): tool-correctness /
   argument-correctness assertions from recorded trajectories (deterministic, runs in mock);
   LLM-judged metrics (task completion) marked `@pytest.mark.live`. Include the curriculum's
   order assertion: `get_shipment_history` **before** `check_customs_calendar`.
5. **Runner** — `evals/run_evals.py` (+ `run_evals.sh` wrapper): runs schema tests, DeepEval and
   promptfoo; writes `evals/reports/latest.json` (pass rate per category); **non-zero exit on any
   regression**. Add `poe evals` task.
6. Add the mock-mode eval job to `.github/workflows/agent-ci.yml`.

## Acceptance
```
uv run poe evals            # exit 0 in mock mode, report written
(break one mock script on purpose) uv run poe evals   # exit non-zero, then revert
```

## Update
`docs/PROGRESS.md` rows 3.1, 3.3, measured pass rate, phase 07.

## Commit
`feat(week3): golden cases, promptfoo + deepeval suites, failing-loud eval runner`
