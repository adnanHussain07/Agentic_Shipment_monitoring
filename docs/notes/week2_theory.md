# Week 2 theory: memory and multi-agent orchestration

Curriculum 2.1. The examples are from [Build 3](../../app/graph/), our LangGraph triage system.

## Three kinds of memory

They answer different questions, so they live in different places.

| Kind | Question it answers | Where it lives here | Lifetime |
|---|---|---|---|
| Context window | What has this specialist seen so far? | The message list in [`carrier_agents.py`](../../app/graph/carrier_agents.py) | One specialist call. Never saved |
| Long-term memory | What did we conclude last time? | The `cases` table, read through [`app/memory/store.py`](../../app/memory/store.py) | Until someone deletes the case |
| Durable execution state | Where did this run stop? | LangGraph's checkpoint tables in Postgres | One thread, across processes |

Mixing them up causes real bugs. We saw one while testing LangGraph: start a new event on a finished
thread, and the old "approved" decision is still in the state. Checkpoints are not memory, so every run
gets its own thread and `run` refuses a used one.

### Long-term memory is a hint

A specialist gets up to five verdicts from earlier runs on the same shipment or the same event code, from
any carrier. That can help, and it can also mislead: three false alarms in a row don't make the fourth hold
a false alarm.

- The prompt calls them hints and asks for evidence from this run's lookups.
- In code, a verdict without the history of its own shipment goes to a person, so memory alone can't decide.
- Each verdict carries the human decision. A reroute someone rejected is a different hint than an approved one.
- Only typed fields are stored, no reasoning. Otherwise a carrier note could reach later runs through a
  model's summary of it. Runs with suspected injection are left out.
- "Earlier" follows the event's `occurred_at`, and an event never sees its own verdict.

We didn't use a vector store. The lookup is by shipment and event code, and an index does that exactly.

## Four orchestration patterns

| Pattern | How it works | Fits when | In this project |
|---|---|---|---|
| Sequential | A's output feeds B | The steps never change | Approval, executor and case after the specialist |
| Supervisor | One place picks the specialist | Each task has one clear owner | Yes: [`supervisor.py`](../../app/graph/supervisor.py) |
| Swarm | Agents hand over to each other | The owner only becomes clear during the work | No. The event names its carrier |
| Hierarchical | Supervisors of supervisors | Teams with their own specialists | No. Three specialists don't need two levels |

Our supervisor is a dictionary lookup. A model would cost a request, add seconds and could pick the wrong
carrier, for a field that is already in the event.

## Pausing for a person

`interrupt()` saves the state and ends the call. Hours later, `Command(resume=...)` continues in any
process that can reach the database. [`prove_restart.py`](../../scripts/prove_restart.py) kills the first
process while it waits and resumes in a second one.

What LangGraph leaves to us:

| Behaviour | What we do |
|---|---|
| The node runs again from its first line on resume | Nothing before `interrupt()` has a side effect |
| Resuming an unknown thread starts a new run without an event | `resume` first checks that the thread waits for a decision |
| Two people can resume at the same moment | A Postgres advisory lock per thread. The second one is refused |
| A crash after the action but before its checkpoint repeats the action | The outbox takes one item per thread and kind |
