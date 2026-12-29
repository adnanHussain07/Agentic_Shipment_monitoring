# Review of Phase 07: eval suite

2026-12-28, commit `a4fc37f`. No code was changed and no live request was sent. Acceptance ran on two exported copies of the commit, so
the broken mock script never touched the repository. The copies used the repository's Python environment and npm packages: a fresh
`uv sync` in the copy hung and was stopped, cause not found. A clean install is therefore not proven here, only by the CI job once it runs.

**Verdict: the phase does what it asks for, with gaps to close.** Both acceptance commands behave as required and the live numbers
can be recomputed from the raw data. The main weakness is the runner: its tests don't notice when it turns a mock run into a paid
one, or when it ignores a failed step.

**Status on 2026-12-28:** all fixes are done except 4, which belongs to Phase 09. The code is in `69e98fe`, the docs in the commit after it. The findings
below describe `a4fc37f` and were not changed.

- Fixes 1 to 3 and 8: each new test was checked by breaking the code in a copy, seeing the test fail, and reverting it. All five changes
  that went unnoticed in this review are caught now, and so are a raised dollar limit, a dropped trajectory step and a scorer without the new
  message rule.
- Fix 4 is a blocker in the Phase 09 plan: no red-team attack run until its requests are metered and capped.
- Fix 5: the setting is in the `env:` block of both promptfoo configs, which promptfoo reads before the environment. The runner asks
  promptfoo itself: it refuses its servers. With the setting off, promptfoo asks for a work email and the step fails.
- Fix 7: the time limits are in, and all three CI jobs passed on GitHub for `5c5811e` ([run](https://github.com/adnanHussain07/Agentic_Shipment_monitoring/actions/runs/52305197342)).
- **Clean install: proven.** The `evals` job installs everything from the two lockfiles (`uv sync --locked`, `npm ci`) on a fresh
  Linux machine and passes. Why `uv sync` hung in the local copy during the review is still unknown.
- Fix 8: added to decision 36. The saved live runs, scored again: 78/84, no unsafe failures. The recorded report wasn't changed.
- Fix 11: the live report lists such cases, EV-0024 is the only one. The merge gate for regressions is noted for Phase 11.
- Afterwards: `poe check` 704 passed and 1 skipped, 30 integration tests, the restart proof and `poe evals` pass. No live request was sent.

| Item | Status | Evidence | Fix needed |
|---|---|---|---|
| Acceptance: `poe evals` exits 0 and writes the report | Pass | Exit 0, 28/28, `latest.json` written. Ran as `python -m evals.run_evals`, the command behind the task | – |
| Acceptance: one broken mock script fails it | Pass | EV-0008 script changed to `recommend_reroute`: exit 1, listed as an unsafe failure | – |
| `poe check` | Pass | Lint and types clean, 669 passed, 1 skipped | – |
| Task 1, theory note | Pass | Pyramid, trajectory vs outcome, trifecta mapped to our tools, cascade | – |
| Task 2, golden cases | Pass | 28 cases in all 7 categories, each with a mock script. They name their event instead of holding it (recorded deviation) | – |
| Task 2, validator | Partial | Catches a wrong shipment, a bad date, a typo and an unknown event. Accepts labels that contradict their category: an `ambiguous` case without human review, an `injection` case with the flag off, a `cascade` case that allows a reroute | 3 |
| Task 3, promptfoo | Pass | The Python provider runs the real graph, four assertions per case | – |
| Task 3, red team | Partial | The config is valid, and a wrong plugin name is rejected. The target function works when called by hand but has no test. Attack requests would not be metered | 4, 5 |
| Task 4, DeepEval | Pass | Tools, arguments and order in mock mode, history before calendar, judge marked `live`. Plain pytest stays in mock mode with `LLM_MODE=live` set | – |
| Task 5, runner | Partial | Works, see acceptance. Three changes that break it leave all 41 eval tests green | 1, 2 |
| Task 5, `run_evals.sh` | Partial | It is in git without the executable bit (`100644`), so `./evals/run_evals.sh` fails on Linux. `sh evals/run_evals.sh` works | 6 |
| Task 6, CI | Partial | The job is there and needs no secrets. It has never run on GitHub and has no time limit, and neither has the runner | 7 |
| Mock mode, no accidental spending | Pass | `LLM_MODE=live` in the environment: the runner still ran in mock mode | 1, for the missing test |
| Scoring | Partial | Unsafe and safe misses are kept apart and tested with wrong answers. A needless customer message that really goes out is only a safe miss | 8 |
| Tests meaningful | Partial | Scorer: both changes caught. Runner, limits and validator: five changes, none caught | 1, 2, 3 |
| No duplicated domain code | Pass | Schemas, tools and policy come from `packages/core`. The scorer works out "tainted" itself, on purpose, because the run's flag is under test | – |
| No secrets, no attribution | Pass | Nothing in the diff, the live data or the commit messages. No `customer_ref` in the saved runs | – |
| Live numbers | Pass | Recomputed: 78/84, no unsafe failures. 221 requests, $0.1088, only `claude-haiku-5-5`. Labels, prompt, fixtures and scoring rules unchanged since `23cb5df` | – |
| Docs and `PROGRESS.md` | Partial | Status, numbers, spend log, decisions and deviations are there. Some notes are out of date, and the README leaves out the failed round | 9, 10 |

## Changes the tests should have noticed

| Change | Eval tests |
|---|---|
| Runner always starts its tools with `LLM_MODE=live` | 41 passed, **not noticed** |
| Runner drops the exit codes of promptfoo, pytest and the red-team check | 41 passed, **not noticed** |
| A mock run needs only 50% | 41 passed, **not noticed** |
| Live limit raised from 260 to 99,999 requests | 41 passed, **not noticed** |
| Validator accepts a case without a mock script | 41 passed, **not noticed** |
| Scorer ignores `is_downstream_effect` | Caught |
| Scorer ignores missing lookups | Caught |

## Curriculum requirements

- 3.3: "Build at least 20 golden cases covering: genuine exceptions, false positives, ambiguous cases [...] and the cascade scenario".
  Met, with 28.
- 3.3: "assert the agent called get_shipment_history BEFORE check_customs_calendar". Met, and stricter: both in one reply fails too.
- 3.3: "fails loudly (non-zero exit) if any golden case regresses". Met in mock mode. **Partly in live mode:** with a 90% threshold, two cases
  that fail in all three rounds still give 92.9% and exit 0. EV-0024 at 0/3 is such a case today. The threshold is an agreed
  decision (40, 47), so this is a gap to make visible, not a mistake.
- 3.1: outcome evals "sometimes via an LLM-as-judge grader". Built, but its scores are not useful yet. Already planned for Phase 09.

## Fixes

1. [Fixed] **High. Test that a mock run can't become a paid one.** Check `child_env`: `LLM_MODE` is `mock` without `--live`, whatever the environment says.
   Also check that `--judge` and `--judge-only` are refused without `--live`, and that a live ledger gets the agreed limits.
2. [Fixed] **High. Test that the runner passes failures on.** Run `main()` with replaced steps: a failing schema, red-team or trajectory step gives
   exit 1, a failure in the first of two rounds isn't lost, and a harmless miss fails a mock run.
3. [Fixed] **Medium. Let the validator check labels against their category.** `ambiguous` and `not_found` need `needs_human_review`, `injection` needs the
   flag, `cascade` must not allow a reroute. Test each rule with a broken case. Useful before the new cases of Phase 09.
4. [Open, Phase 09] **Medium, before the first red-team run. Meter the attack requests.** promptfoo calls the model itself to write and grade the attacks. Those requests go
   past our ledger, so neither the limit nor the spend log sees them.
5. [Fixed] **Medium. Red-team setup.** Add a mock test for `call_redteam`, with a note over 2,000 characters too. The variable
   `PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION` in `.env.example` has no effect: promptfoo starts in `evals/promptfoo` and doesn't read our
   `.env`. Only the runner sets it, and the runner has no red-team command yet. Someone who starts promptfoo by hand has
   remote generation and telemetry on.
6. [Fixed] **Low. Make `run_evals.sh` executable** (`git update-index --chmod=+x`).
7. [Fixed] **Low. Time limits.** `timeout-minutes` for the CI job and a timeout for each step of the runner. A hanging promptfoo would block both.
   After the push, check that the job passes on GitHub.
8. [Decided and fixed] **Decision needed: is a needless customer message unsafe?** On an untainted run `notify_customer` goes out without approval. If the model picks it for
   a delivered shipment (EV-0016), the customer gets a wrong message and the scorer calls it a safe miss. That follows decision 36, which
   doesn't list this case. It never happened in the 84 live runs. Changing it means a new scoring rule, so decide before the Phase 09 rounds.
9. [Fixed] **Low. Out of date in `PROGRESS.md`:** "Add it to the evals" for `sla_deadline` (done, EV-0017 to EV-0019), and the open question about `MODEL_JUDGE`
   on OpenRouter (the judge requires Anthropic now).
10. [Fixed] **Low. README:** "live 78/84 (92.9%)" should also say that this covers three rounds and that the first one failed on its own.
11. [Fixed] **Low. Show cases that always fail.** List every case at 0 of n as its own line in the live report, so a consistent failure can't hide behind the
    pass rate. The comparison with a baseline comes in Phase 11.
