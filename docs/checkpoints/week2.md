# Week 2 checkpoint

Curriculum 2.8. Short answers, each with the code or test that backs it.

## Context window, cross-run memory, durable state: which one where?

They answer different questions. The **context window** is what one specialist has seen in this call; it is a message list and is
never saved. **Cross-run memory** is what we concluded on earlier cases; it is a query on the `cases` table and only a hint.
**Durable state** is where this run stopped; it is a LangGraph checkpoint in Postgres, one thread per run.

Mixing them up causes bugs. A new event on a finished thread would still find the old "approved" in its state, so a used thread is
refused.

Evidence: [theory notes](../notes/week2_theory.md), [`app/memory/store.py`](../../app/memory/store.py),
[`checkpointer.py`](../../app/graph/checkpointer.py), [`test_memory.py`](../../tests/unit/test_memory.py).

## A human approval that survives a restart

[`prove_restart.py`](../../scripts/prove_restart.py) starts a run in its own process, waits until it pauses for approval, and kills the process
without any cleanup. A second process then approves the same thread. The specialist doesn't run again, the action is recorded
once, and a second decision is refused. Since Phase 06 the tools run over MCP in this proof, and it also checks that no server process
is left behind.

A crash after the approval is covered too: the action is not lost and not repeated
(`test_a_crash_after_the_action_does_not_repeat_it` in [`test_graph.py`](../../tests/unit/test_graph.py)).

## The same system in an explicit graph and with roles

| Per triage | LangGraph | CrewAI Flow | CrewAI Crew |
|---|---|---|---|
| Requests | 2.4 | 2.4 | 4.4 |
| Tokens in / out | 6,277 / 1,217 | 6,311 / 1,232 | 11,532 / 2,214 |
| Cost without caching | $0.00124 | $0.00125 | $0.00226 |
| Correct on the first attempt | 5/5 | 4/5 | 4/5 |

The Crew's manager costs 1.8 times as much and only finds out what the event already says: the carrier. In return for writing the
edges ourselves, LangGraph gives us one place for the approval, a lock, and recovery after a crash. With five runs per version,
one point of difference in correctness means nothing.

Evidence: [comparison](../comparisons/week2_orchestration.md), [measurements](../../weeks/week2/crewai/COMPARISON.md).

## Build, secure and test an MCP server

- **Built:** four tools and a resource over stdio and HTTP, with JSON Schema 2020-12 from our Pydantic models. HTTP keeps no
  session, so any copy of the server can answer any request.
- **Secured:** every HTTP call needs a signed token that is valid for 10 minutes. Issuer, audience, algorithm and scope are checked. An
  outside client can neither see nor call `notify_customer`.
- **Tested:** 22 integration tests, and [real clients](../mcp_client_tests.md). The Inspector and Claude Code pass. **Claude Desktop is
  still open**, so this item is not complete.

The graph is a client of the same server. A tool call takes about 13 ms over stdio and 23 ms over HTTP, against 0.07 ms in
process. A triage takes seconds, so that is a fair price.

Evidence: [`app/mcp_server/`](../../app/mcp_server/), [`mcp_client.py`](../../app/tools/mcp_client.py),
[`test_mcp_server.py`](../../tests/integration/test_mcp_server.py).
