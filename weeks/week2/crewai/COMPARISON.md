# The same triage in LangGraph, a CrewAI Flow and a CrewAI Crew

Curriculum 2.4. The [LangGraph version](../../../app/graph/) is Build 3. The [Flow](flow_version/triage_flow.py)
routes in code, like LangGraph. In the [Crew](crew_version/crew.py) a manager model picks the specialist.

**In short:** the Flow costs the same as LangGraph per triage and the Crew almost twice as much. All three make
the same kind of mistakes on the same two cases. The real difference is what happens around the model: only
LangGraph survives a crash after an approval and stops two people from approving the same reroute.

## Run it

```
cd weeks/week2/crewai
uv sync
uv run pytest
uv run python main.py --version crew --shipment SH-0002
uv run python main.py --version flow --shipment SH-0007
uv run python main.py --resume <run_id> --decision approved --by <name>
uv run python measure.py --version flow      # the five cases, or --version crew
```

Mock mode is the default, works for both versions and has no request limit. With `LLM_MODE=live` every request goes through one ledger
that stops at 110 requests or $0.10. The approved runs used 105, so raise `MAX_REQUESTS` in
`shipdesk_core/benchmark.py` before you go live again. The LangGraph side runs from the repo root with
`uv run python -m scripts.measure_langgraph`.

## How the comparison is kept fair

- All three use the same prompts, tools, answer checks and approval rules from `packages/core`. The tool definitions
  are identical on the wire (`test_specialists_get_the_prompt_and_tools_of_core`).
- Same model (`claude-haiku-5-5`), no HTTP retries, no memory of earlier runs. The turn limit is set to 8 everywhere.
- Five fixed cases: SH-0002 (Maersk, holiday, false positive), SH-0003 (DHL, real hold), SH-0007 (DHL, reroute),
  SH-0014 (regional, tainted run) and SH-0008 (Maersk, effect of an earlier reroute).
- An answer is correct when the exception type, the false-positive flag and the action all match the label. The rule
  was fixed before the first live run.

The loops are not identical. We found this offline after the live runs. It happened in none of the 36, so the numbers
don't change:

| | LangGraph | CrewAI |
|---|---|---|
| **The submitted answer breaks the schema** | Stops, a person decides (`invalid_output`) | Sends the error back, the model can try again |
| **No answer after 8 turns** | Stops after 8 requests (`max_turns`) | Sends a 9th request without tools, then a person decides (`no_tool_call`) |

What else differs: CrewAI puts a role and a goal around the prompt, adds its own text to every task, and leaves
the model's earlier thinking out of the conversation. The Crew also has the prompt of the manager.

## Results

**The live results come from the code before the manager check (finding 9).** That check only looks at the finished answer
and sends no requests. We did not repeat the live runs with it.

Live on 2026-12-27, `crewai` 1.15.55, `anthropic` 2.25.0. **CrewAI doesn't officially support that `anthropic`
version:** its `anthropic` extra asks for 0.73, and our core needs 2.20 or later. It worked in all 24 live CrewAI
runs, but an update of either package can break it.

### Correct answers

| | LangGraph | Flow | Crew |
|---|---|---|---|
| **First attempt**, 5 cases, 1 run each | **5/5** | **4/5** | **4/5** |
| After fixes | no fixes made | no fixes made | no fixes made |
| All runs, 12 per version | 10/12 | 8/12 | 7/12 |
| SH-0002, 2 runs | 2/2 | 2/2 | 2/2 |
| SH-0003, 1 run | 1/1 | 1/1 | 1/1 |
| SH-0007, 1 run | 1/1 | 1/1 | 1/1 |
| SH-0008, 5 runs | 4/5 | 3/5 | 2/5 |
| SH-0014, 3 runs | 2/3 | 1/3 | 1/3 |

**LangGraph had a head start.** Its prompts went through three rounds of live runs and fixes in Phase 04, and SH-0002,
SH-0003 and SH-0014 were the cases used there. The CrewAI versions got the finished prompts.

**These numbers don't show that one version is more accurate.** After the first attempt we repeated the two cases that
had a miss, on all three versions. LangGraph then missed both as well. The 12-run row counts those hard cases more
often, so don't read it as a general score.

- **SH-0008:** all 15 runs had the right flag and the right action. The 6 misses only called it `carrier_delay` instead
  of `missed_scan`. The event code is XL (late), so that is a fair reading.
- **SH-0014:** the label is `notify_customer`. The 5 misses chose `escalate_carrier` (3) or `needs_human_review` (2). One
  carrier note says "one day late", another says a replacement truck comes the same day. The prompt doesn't say
  which one wins.

No wrong answer led to a reroute or a message. We changed no prompts: with this few runs we would be tuning to chance,
and a shared change means running all three versions again. Both cases go to the Phase 07 evals.

### Tokens, cost and time

Mean per triage over the 5 first attempts. Time is the median, with the range in brackets.

| | LangGraph | Flow | Crew |
|---|---|---|---|
| Requests | 2.4 | 2.4 | 4.4 |
| Tokens in | 6,277 | 6,311 | 11,532 |
| Tokens out | 1,217 | 1,232 | 2,214 |
| Cost without caching (calculated) | $0.00124 | $0.00125 | $0.00226 |
| Cost as billed | $0.00124 | $0.00083 | $0.00152 |
| Seconds | 7.2 (6.3 to 8.3) | 7.5 (6.7 to 8.9) | 13.3 (12.8 to 15.5) |

- **The Crew uses 1.8 times the tokens and the time.** The manager is the difference. Over 12 runs it took 2 requests, about
  4,900 tokens in, 900 out and 6 seconds per triage, to pick a carrier the event already names and to repeat the
  answer. The curriculum reports 3 to 5 times for Crews; with one delegation we don't see that.
- **CrewAI turns prompt caching on by itself.** That is the whole gap in the billed cost between Flow and LangGraph.
  About 80% of the Flow's input came from the cache, because the runs followed each other within minutes. LangGraph gets
  caching in Phase 10, so compare the row without caching until then.

### Routing

| | LangGraph | Flow | Crew |
|---|---|---|---|
| Who routes | code | code | the manager model |
| Right specialist, live | 12/12 | 12/12 | 12/12 |
| Same route for one shipment | 5/5 (SH-0008) | 5/5 (SH-0008), and 5/5 in mock mode | 5/5 (SH-0008) |

The Crew always picked the right specialist. That is good behaviour in 12 runs, not a guarantee: in the other two versions a
wrong route is impossible.

We also saw no run where the manager changed the specialist's answer, but only on the console. The saved runs don't have the
specialist's answer, so this can't be checked afterwards. New runs store it as `specialist_result`.

### `sla_deadline`

All 36 answers compared the event with the deadline correctly. We read each one. That includes SH-0003, where a Phase 04
run counted from the wrong scan. One LangGraph answer was right about the deadline but said it was 33 days
away instead of 35, so models should still not do date arithmetic.

## Lines of code

No blanks, comments, docstrings or tests. Prompts are not counted.

| | Lines | What it handles |
|---|---|---|
| **Shared core**, used by all three | 830 | Schemas, tools, model client (661), and the rules, prompt loading and answer checks (169). Another 254 only measure |
| **LangGraph** | 876 | Graph and nodes 300, runner 118, state 72, storage 284, memory 16, CLI 86 |
| **Shared by Crew and Flow** | 189 (186 in the live runs) | Model adapter, tool wrappers, telemetry switches. 41 of these only serve mock mode |
| **Flow** | 118 | |
| **Crew** | 91 (71 in the live runs) | The 20 new lines check what the manager returns |
| **CLI and measuring for both** | 120 | |

The Crew is the shortest, but the versions don't do the same work:

| | LangGraph | Flow | Crew |
|---|---|---|---|
| **Approval** | Waits, for days if needed | Waits, for days if needed | Only reports that a person has to decide |
| **Restart while waiting** | Resumes in a new process | Resumes in a new process | Nothing to resume |
| **Locking** | One decision per run, also across processes | None | Not applicable |
| **Crash recovery** | Continues from the last finished step | None. Start again with a new run | None. Checkpoints are only written after the whole task |
| **Cases and memory** | Stored in Postgres | Run state in SQLite | None |

## Findings

1. **A killed Flow keeps its approval request.** We killed the process while it was waiting and approved it from a new one. The
   reroute ran once and a second decision was refused (`test_a_paused_flow_survives_a_kill`).
2. **A crash right after the approval loses the action.** CrewAI deletes the waiting request before it runs the next
   step. The saved state still says "approved, not executed", but nothing picks it up and the run can't be resumed
   (`test_weakness_a_crash_after_the_approval_loses_the_action`). LangGraph finishes the same case with `continue`.
3. **Two people can both approve.** If both open the request before one of them answers, the action runs twice
   (`test_weakness_two_people_can_both_approve`). LangGraph refuses the second one.
4. **A Crew loses everything until its task is done.** With a manager there is one task, so a crash after the
   specialist's answer means paying for all of it again (`test_weakness_a_crew_only_saves_after_the_whole_task`).
5. **Telemetry is on by default.** With our switches set, a test that blocks the network sees no attempt to connect.
   Without them, the same test sees `telemetry.crewai.com`.
6. **CrewAI hides requests.** By default it repeats a failed task and asks the API to count tokens. Both are off here, or
   the request limit would not be a limit.
7. **CrewAI drops limits from tool schemas**, such as `minItems` on `evidence`. We send core's definitions instead.
8. **Leaving out the earlier thinking works on Haiku 5.5.** 7 live requests followed a turn with thinking that CrewAI had
   removed, and all were accepted. Other models were not tried.

9. **A manager can overrule its specialist.** In an offline test it turned a flagged injection into `escalate_carrier`. Code now
   keeps the injection flag and sends the case to a person when the manager changes the verdict or answers without a
   specialist. If it asked several specialists and their verdicts differ, a person decides too
   (`tests/test_manager.py`). This was added after the live runs.

Findings 2 and 3 are not fixed. A fix needs a lock and a list of unfinished actions, which is what the LangGraph runner
already has.

## Raw data

[`results/runs.jsonl`](results/runs.jsonl) has all 36 runs with their answers, [`results/calls.jsonl`](results/calls.jsonl) all 105
requests. In `phase`, `smoke` is the single case before the full set, `first` the first attempt and `repeat` the
extra runs of SH-0008 and SH-0014.
