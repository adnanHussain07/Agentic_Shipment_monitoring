# Review of Phase 08: observability

2026-12-28, commit `641551d`. No code was changed, no live model request was sent and nothing was sent to Langfuse. Code was only broken
on purpose in exported copies of the commit, outside the repository.

**Verdict: the tracing does what the phase asks for, but the phase is not done yet.** `uv run poe check` failed on this machine, and two
promises don't hold: the local file can lose most of a trace, and a one-word carrier note can get into it. The core works: one trace
from the supervisor to the MCP server, and the bug can be found from the trace alone.

**Status on 2026-12-28:** all fixes are done. The findings below describe `641551d` and were not changed.

| Fix | Status | What was done |
|---|---|---|
| 1 | Done | The delay that sending adds is measured in process, without the imports: at most 7 s. The full command has its own limit of 120 s for a real hang |
| 2 | Done | A failed write loses its own span only, and trouble with Langfuse never pauses the file. The wait for a locked file is limited to 1 s, or a locked file would now hold up every span |
| 3 | Done | On a tainted run only known fields in their own format are shown, everything else the model writes is hidden. Tested with a one-word and a paraphrased note, in the file and in what is sent. Two more leaks were found and closed: error texts that repeat the input, and made-up tool names. Decision 50 is corrected |
| 4 | Done | All missing tests are there. 16 changes that break the code were made in copies, and each one is caught. The inconclusive one is settled: the slow Langfuse tests never notice a missing pause, the new test does |
| 5 | Done | Recorded as a deviation: Langfuse Cloud only, self-hosting wasn't tested |
| 6 | Done | The root span has `gen_ai.agent.name`, checked against the conventions |
| 7 | Done | All three CI jobs passed on GitHub for `572ecab` ([run](https://github.com/adnanHussain07/Agentic_Shipment_monitoring/actions/runs/52330559947)): 745 passed and 1 skipped, 34 integration tests, evals 28/28. The new file lock and the slow Langfuse tests ran on Linux there |

Afterwards: `poe check` 745 passed and 1 skipped, 34 integration tests, `poe evals` and the restart proof pass. No live request was made and nothing was sent to
Langfuse. The bug of run 1 and run 2 can still be found under the new rule, checked by comparing traces and not with a new blind test.

| Item | Status | Evidence | Fix needed |
|---|---|---|---|
| Acceptance: `poe check` | **Fail** | Lint and types clean. Tests: 2 failed, 730 passed, 1 skipped. `test_langfuse_trouble_is_one_warning[down]` and `[slow]` hit their 28 s limit. Run alone all three variants pass, in 27.2, 24.0 and 24.0 s | 1 |
| Acceptance: `inject_bug_demo.py` | Pass | Exit 0, prints the `trace_id`, 17 spans written. Asked `NL`, sent `CN`, received `CN`, verdict `no_action`. Langfuse not tested again | – |
| Postgres tests | Pass | 34 passed, including a run resumed by another process in the same trace, and the server joining the trace over stdio and HTTP | – |
| Task 1, exporters | Partial | JSONL and OTLP work. "optional self-host compose profile documented" is missing: the README only says the host can be your own | 5 |
| Task 1, "always a JSONL span exporter" | Partial | One failed write stops the file for 60 seconds: of 10 spans, 0 were kept, though only the first write failed | 2 |
| Task 2, agent, tool and LLM spans | Pass | All attributes named in the phase file and in 3.4 are in the demo trace | – |
| Task 2, attribute names | Partial | `gen_ai.workflow.name` was replaced by `gen_ai.agent.name` in the current conventions (their changelog, PRs #126 and #354). `names.py` says the names were checked. `cache_write` and cached tokens counted as input are right | 6 |
| Task 2, privacy | Partial | Notes, customer data and keys stay out in the tests. A note of one word that the model repeats in `reasoning` or `evidence` gets into the trace. Decision 50 says carrier notes never get in | 3 |
| Task 2, MCP boundary | Pass | Server spans are children of the client's `MCP send` spans, with arguments on both sides | – |
| Task 3, `trace_id` in state and CLI | Pass | In `TriageState`, printed by the CLI, same ID after a resume. The API comes in Phase 12 | – |
| Task 4, trace-only debugging | Pass | Both saved traces have 17 spans, and the values in the write-up match them: hop 3 is empty in run 1 and `CN` in run 2. How the blind sessions were set up can't be checked from the repository | – |
| Task 5, tests | Partial | Leak tests are good, and one proves that it would see a leak. Several changes go unnoticed, see below | 4 |
| Mock mode | Pass | The demo ignores `LLM_MODE=live` without `--live`. `poe evals`: 28/28 | – |
| No duplicated domain code | Pass | Redaction, prices, prompts and schemas come from `packages/core` | – |
| No secrets, no attribution | Pass | Only made-up keys in the tests, nothing in the commit messages | – |
| Langfuse setup | Pass | Endpoint, Bearer key, project ID header, version header, no gRPC and 3.22 as the oldest version all match the Langfuse docs today | – |
| CI | Not run | The eight commits of this phase are not pushed, the last green run is for `ada9628` | 7 |
| Docs and `PROGRESS.md` | Partial | Rows, numbers, spend log, decisions and deviations are there, and 770 tests is right. Needs correcting where the fixes below change a claim | 2, 3 |

## Changes the tests should have noticed

Each change was made in its own copy. The tests were `test_observability.py`, `test_trace_demo.py` and `test_redaction.py`, without the three
slow Langfuse variants. The unchanged copy passed.

| Change | Tests |
|---|---|
| The last scrub before export is switched off | 48 passed, **not noticed** |
| Exception text stays in the events of library spans | 48 passed, **not noticed** |
| A failed tool call isn't marked as an error on its span | 48 passed, **not noticed** |
| Live cost ten times too high | 48 passed, **not noticed** |
| `gen_ai.agent.id` of the specialists is wrong | 48 passed, **not noticed** |
| No pause after a failed send | 48 passed, not noticed. Of the slow variants, `rejected` passes too. `down` timed out, but it had almost no time left without the change, so that proves nothing |
| Prose on a tainted run isn't hidden | Caught |
| Carrier notes stay in tool results | Caught |
| Traces may go over plain http | Caught |

## Fixes

1. **Make `poe check` green again (blocker).** The limit of 28 s covers the whole command, and importing `app.cli` alone took 20 to 22 s here, about
   two thirds of it `anthropic` (known, see the Phase 10 note in `PROGRESS.md`). The triage itself took 3 s. So the test measures the import. Measure only
   the delay that tracing adds, for example by timing `tracing()` in process with the slow receiver, and give the full command a generous limit. Raising
   the limit alone isn't enough: the slow server waits 30 s, so the test could no longer tell a hang from a slow import.
2. **Don't pause the local file.** `SafeExporter` wraps the file and Langfuse, and after one failure it drops everything for 60 s
   (`observability/otel_config.py:140`). For the file that means one short lock by another program loses the rest of the trace, and `PROGRESS.md` says "The
   local file has every span that ended". Pause only the remote exporter, and test that the next write after a failed one arrives.
3. **Hide one-word prose on a tainted run.** `codes_only` keeps any string of up to 64 letters, digits and `_:.+-`, so the note `GATECODE-4711-Mueller`,
   repeated by the model, was written to the trace. With `TRACE_EXPORT=langfuse` the same text would be sent. Always hide `reasoning` and `evidence` on a tainted
   run, whatever their shape. A lookup argument can carry one word too: keep only values in the format of a shipment ID, country or date, or write
   the remaining gap into decision 50. Add the one-word note to the leak test.
4. **Add the missing tests:** the last scrub and exception events with a span from another library, the error mark on a `ToolError`, the cost against a
   known price, `gen_ai.agent.id`, and the pause after a failed send (count the requests at the receiver).
5. **Document self-hosting.** Phase file: "optional self-host compose profile documented". A short section with the link to Langfuse's own compose file and
   the settings for a local host is enough. Or record it as a deviation, since the decisions table already says Cloud and not self-hosted.
6. **Replace `gen_ai.workflow.name` with `gen_ai.agent.name`** on the root span, and correct the check date in `observability/names.py`. The saved traces stay as they are.
7. **Push and wait for CI** after the fixes. The slow tests and the file lock have never run on Linux for this phase.

Fixes 1 to 3 should be done before Phase 09 starts, 1 because every later phase needs a green check, 3 because the security review will rely on decision 50.
