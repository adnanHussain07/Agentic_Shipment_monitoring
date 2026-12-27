# Phase 05 review

- **Date:** 2026-12-27
- **Commit reviewed:** `301cbff` (branch `week2`)
- **Verdict:** partial. The builds work and every token, cost, time and score figure is correct. Two code problems should be fixed
  before Phase 06: the Crew's manager can undo the injection gate (fix 1), and mock mode stops working after 110 requests (fix 2).

No live request was sent. The two live acceptance commands were run in mock mode, and their live result was checked in
`weeks/week2/crewai/results/`.

**Status on 2026-12-27:** fixes 1 to 6 are fixed, the code in `04e9d6b` and the docs in the commit after it. Fix 7 stays open until
the `crewai` job has run on GitHub. The findings below describe `301cbff` and were not changed.

## Findings

| Item | Status | Evidence | Fix needed |
|---|---|---|---|
| Acceptance: `uv sync && uv run pytest` | Pass | 82 packages, `25 passed in 56.54s` | – |
| Acceptance (live): `main.py --version crew --shipment SH-0002` | Pass in mock mode, not repeated live | Exit 0, `no_action`, 5 requests, manager then Maersk specialist. The saved live smoke run is correct | – |
| Acceptance (live): `main.py --version flow --shipment SH-0002` | Pass in mock mode, not repeated live | Exit 0, `no_action`, 3 requests. The saved live smoke run is correct | – |
| `uv run poe check` | Pass | `476 passed, 11 deselected`, lint and types included | – |
| Postgres integration tests | Pass | `8 passed` | – |
| mypy in the CrewAI project | Pass | No issues in 17 files | – |
| Task 1: Crew | Partial | Three specialists, hierarchical, `TriageResult` out. The final checks only look at the manager's version of the answer, `crew_version/crew.py:41` | 1, 3 |
| Task 2: Flow, approval and resume | Pass | Through the CLI: SH-0007 paused, was approved from a new process and executed. The second approval was refused, exit 1. The kill test passes. The lost and the double action are documented and tested | – |
| Task 3: `main.py`, mock mode | **Fail** | Works today, but mock runs share a saved limit of 110 requests. After 22 mock Crew runs: `BudgetExceeded: stopped before request 111` | 2 |
| Task 4: measurements | Pass | Requests, tokens, cost, time, scores and routing recalculated from the 36 runs and 105 requests, all match. Lines of code recounted, all match: 876, 118, 71, 186, 120 | – |
| Task 4: how the comparison is described | Partial | "Same 8 turn limit" and "no automatic retries" are not exact, and two claims have no saved evidence | 3, 4, 5 |
| Task 5: the 2.6 table | Pass | All five columns are there, unmeasured ones are marked | – |
| Curriculum 2.4: "note which one took less code to reach the same correctness bar" | Pass | Crew 71, Flow 118, with what each one leaves out | – |
| Curriculum 2.4: Tasks that mirror "routing + triage + approval steps" | Partial, accepted | The Crew only reports that approval is needed. Logged as a deviation | – |
| No duplicated domain code | Pass | Prompts, tools, policy and answer checks all come from `packages/core` | – |
| No secrets | Pass | No key patterns in tracked files, `.env` is ignored. The request log holds no message text | – |
| Tests are meaningful | Partial | Real process kills, a blocked network with a counter-check, requests compared on the wire. Nothing tests a manager that changes the answer, an invalid submission or the turn limit | 1, 3 |
| Docs and `docs/PROGRESS.md` | Pass | Rows 2.4, 2.6 and 05, deviations, decisions and spend are filled in. Test counts match | 6 |
| CI | Not proven | The last GitHub run is green, but on `5e89f6a`. The branch is 9 commits ahead, so the `crewai` job has never run there | 7 |

## Fixes

### Should be fixed before Phase 06

1. [Fixed] **The Crew's manager can undo the injection gate.** `run_crew` checks only what the manager returns. The specialist's own
   answer is in `case.submitted`, but it is only printed when it differs.
   - Tested offline on SH-0015 with a manager that changes the answer. The specialist said `needs_human_review` with
     `injection_suspected=true`. The final result was `escalate_carrier` with `false`, no review reason and no approval.
   - On SH-0007 the same kind of change turned `recommend_reroute` into `no_action`.
   - A Crew executes nothing, so no action ran. The rule "`injection_suspected=true` always forces `needs_human_review`, in code" is
     still broken.
   - Fix: run the checks on `case.submitted`. If the manager's answer differs, send the case to a person or keep the
     specialist's answer. Add a test for both cases above.

2. [Fixed] **Mock mode stops after 110 requests.** `open_ledger` uses the live limit for mock runs too, and keeps the count in
   `data/week2_mock/calls.jsonl` (`packages/core/src/shipdesk_core/benchmark.py:73`). `scripts/measure_langgraph.py` shares
   that file. It now holds 28 requests.
   - This breaks "Mock mode must always work".
   - Fix: apply the saved limit to live runs only. Add a test that starts from a full mock ledger.

### Smaller

3. [Fixed] **CrewAI's loop is not the same as LangGraph's, and the comparison says it is.** Both were tested offline on the Flow:
   - Invalid answer (`confidence` 2.0): CrewAI sends the error back and the model tries again, 4 requests instead of 3.
     LangGraph stops with `invalid_output`.
   - No answer: CrewAI sends 9 requests, 8 turns and a forced last one. The reason is saved as `no_tool_call`, LangGraph
     saves `max_turns`.
   - Neither happened in the 36 live runs, so no number changes.
   - Fix: correct "same 8 turn limit, no automatic retries" in `COMPARISON.md`, and add a test for each case.

4. [Fixed] **"Never changed the specialist's answer" can't be checked.** `runs.jsonl` doesn't store the specialist's answer. A
   difference was only printed to stderr. Fix: add the field to `RunRecord` for later runs, and say in `COMPARISON.md` that
   this was seen on the console.

5. [Fixed] **The live host check has no evidence.** `COMPARISON.md` finding 5 says the only host was `api.anthropic.com`, but no log or
   script for it is in the repo. Fix: remove the sentence or say that the log was not kept. The offline telemetry test is enough.

6. [Fixed] **`measure.py` is not documented.** `COMPARISON.md` only gives the command for the LangGraph side. Fix: add
   `uv run python measure.py --version flow` there and in `CLAUDE.md`.

7. [Open until CI runs] **The `crewai` CI job has never run on GitHub.** Fix: push the branch when you are ready and check that job.
