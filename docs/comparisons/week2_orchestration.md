# Week 2: how the orchestration options differ

Curriculum 2.6. The first three columns are our own builds: [Phase 04](../../app/graph/) and
[Phase 05](../../weeks/week2/crewai/COMPARISON.md). The last two are **not measured**. They come from the curriculum and
the [Week 1 sources](week1_architecture.md#sources). We didn't build with Microsoft Agent Framework, Phase 13 was skipped.

| | LangGraph | CrewAI Flow | CrewAI Crew | Agent SDK subagents (not measured) | Microsoft Agent Framework (not measured) |
|---|---|---|---|---|---|
| **Who decides the route** | Our code | Our code | A manager model | The parent model | The model (Agent) or code (Workflow) |
| **Same route every time** | Yes, by design. 12/12 right | Yes, by design. 12/12 right | 12/12 right, but not guaranteed | Not guaranteed | Depends on the mode |
| **Requests per triage** | 2.4 | 2.4 | 4.4 | – | – |
| **Tokens per triage, in / out** | 6,277 / 1,217 | 6,311 / 1,232 | 11,532 / 2,214 | – | – |
| **Cost per triage without caching** | $0.00124 | $0.00125 | $0.00226 | – | – |
| **Seconds per triage, median** | 7.2 | 7.5 | 13.3 | – | – |
| **Correct on the first attempt** | 5/5 | 4/5 | 4/5 | – | – |
| **Waits for approval, survives a kill** | Yes, Postgres | Yes, SQLite | No | Conversation only | Workflow checkpoints |
| **Crash after the approval** | Continues, action runs once | **Action is lost** | Not applicable | – | – |
| **Two people approve** | Second one is refused | **Action runs twice** | Not applicable | – | – |
| **Lines of code**, without shared core | 876 | 118 + 189 shared with the Crew | 91 + 189 shared with the Flow | – | – |
| **Best fit** | Long waits, money, several workers | A fixed sequence with one approver | Prototypes, work where the route is not known in advance | A few parallel lookups | Azure shops |

Requests, tokens, cost, time and first-attempt scores are based on **5 runs per version**, one per case, and routing on
**12 per version**. All on `claude-haiku-5-5` on 2026-12-27. The two crash and approval rows come from offline tests.

- LangGraph's prompts already had three rounds of live fixes in Phase 04. The others got the finished prompts.
- CrewAI ran on `anthropic` 2.25.0, which it doesn't officially support (it asks for 0.73).
- When we repeated the two hard cases, all three versions missed both at least once. One point difference in the first
  attempt says nothing about the framework.

## What we take from it

**Don't pay a model to route when the data already has the answer.** The event names its carrier. The Crew's manager took
2 extra requests and 6 seconds to find the same thing. A manager makes sense when nobody can write the rule down.

**The framework didn't change the quality of the answers in a way we could measure.** Prompt, tools and model were the same.
What differed is cost, control, and what happens when something goes wrong.

**"Persisted" is not the same as "safe".** The Flow keeps a waiting approval through a kill, as the documentation promises.
It doesn't promise a lock or a retry, and we could lose an action or run it twice. Ask any framework these
three questions: what happens if it dies after the yes, if two people say yes, and if it dies halfway?

**Lines of code hide the scope.** The Flow is much shorter than the LangGraph version. Most of the difference is locking,
crash recovery and storing cases, which the Flow doesn't have.

**Our choice stays LangGraph** for the capstone, because a reroute costs money and must happen exactly once. For a tool with
one approver and cheap actions, the Flow would be enough.

**Tools don't have to belong to the framework.** Since Phase 06 the graph calls its tools over
[MCP](../../app/mcp_server/), and any framework in this table could use the same server. It adds 2 to 4 ms per call
over stdio, plus 1 to 1.5 seconds once to start the server. The numbers above are from before that change.

## What the curriculum says, and what we saw

| Curriculum | Our result |
|---|---|
| Crews cost 3 to 5 times a single agent | 1.8 times, with one delegation per triage |
| Flows cost less than Crews | Confirmed, the same as LangGraph |
| Flow state is persisted and resumable | Confirmed for a waiting approval. Not for a crash after it |
| Crews are not durable | Mostly still true. Checkpoints exist, but only after a finished task |
