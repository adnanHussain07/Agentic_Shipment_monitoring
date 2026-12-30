# Week 1: how the agent platforms differ

Curriculum 1.6. The first two columns are our own experience from [Build 1](../../weeks/week1/raw_loop/README.md)
and [Build 2](../../weeks/week1/sdk_agent/README.md). The other three come from their documentation; we
built with LangGraph and CrewAI in Phases 04 and 05. Versions and maturity were checked on **2026-12-26**.

| | Raw loop | Claude Agent SDK | LangGraph | CrewAI | Microsoft Agent Framework |
|---|---|---|---|---|---|
| **State** | A flat message list we manage | A flat message list, compacted automatically | A typed `StateGraph` with nodes and edges | Role-based `Crew`, or event-driven `Flow` | `Agent`, or graph-based `Workflow` |
| **Who picks the next step** | The model picks tools; our code decides whether to continue | The model, with hooks and permissions around it | Our code through edges, or a supervisor model | The model (Crew) or our code (Flow) | The model (Agent) or our code (Workflow) |
| **Durability** | None | Conversation saved to local disk, or to your own store through an adapter. No graph state | Checkpointers for Postgres and others, resume after a crash | Flows: `@persist`. Crews: checkpoints after each task | Checkpoints after each workflow step |
| **Several agents** | By hand | Subagents called like tools | Subgraphs, supervisor, swarm | Agents in a Crew, or a Flow that runs Crews | Multi-agent workflows |
| **Version** | n/a | 0.2.205 (2026-12-24) | 1.3.6 (2026-12-22) | 1.15.54 (2026-12-19) | 1.29.0 (2026-12-18) |
| **Maturity** | n/a | Still 0.x and marked alpha on PyPI. Releases almost daily | 1.0 in October 2025, no breaking changes until 2.0 | 1.0 in October 2025, but 1.15.29 had breaking changes | 1.0 in April 2026, successor to AutoGen and Semantic Kernel |
| **Choose it for** | Learning, or control nothing else gives | One agent or a few, on Claude, with little code | Branching, long waits, approval, crash recovery | Work that splits into clear roles, fast prototypes | Azure shops that want agents and graphs in one framework |
| **Avoid it for** | Production, once it needs state or approval | Complex control flow, other model providers | An agent with one or two tools | Tight token budgets, runs that must repeat exactly | Teams that need a long production track record |

## What changed since the curriculum was written

| Curriculum | Now |
|---|---|
| CrewAI "0.105+" | 1.x since 2025-10-20. The number was already out of date |
| CrewAI Crews "are not inherently durable" | Crews can write checkpoints and resume from them. An earlier docs version called the feature an early release, so test it before relying on it. Phase 05 did: a checkpoint is only written after a finished task |
| LangGraph: no breaking changes until 2.0 | Still the stated commitment. 1.0 has active support until 2.0 is out |
| Microsoft Agent Framework 1.0 in April 2026 | Confirmed: 2026-04-02, with a promise of stable APIs and long-term support |
| Agent SDK "GA ~1 year" | We found no GA statement. PyPI lists it as alpha, and 0.2.129 had breaking changes |

We left out the curriculum's adoption figures and its "3-5x token cost" for CrewAI. They come from single
third-party sources; Phase 05 measures tokens on our own task instead.

## Build 1 against Build 2: our numbers

| | Raw loop | Agent SDK |
|---|---|---|
| Lines of code, whole file (Phase 02) | 155 | 308 |
| Lines of code, `run_agent` (Phase 02) | 53 | 25 |
| Tokens for one live run | 3,933 in / 1,240 out | 6,343 in / 1,153 out |
| Extra install | none | about 150 MB, it includes a CLI |
| Offline testing | Runs fully on the mock client | Only a replay, the SDK can't use the mock |

The token rows are different shipments on different models, so they show the size of a run and not a winner.

**What the SDK gave us.** The loop, the pairing of results with calls, compaction, and hooks around every
tool call.

**What it cost.** Control and visibility. It adds its own text to each request. The permission callback is
easy to bypass: a tool in `allowed_tools` is approved without asking it. A call to an unknown tool never
reaches our hooks.

**What neither gave us.** A rule like "always ask a person before a reroute" that the model can't get
around, and a run that survives a restart while it waits for that person. This is why the capstone uses
LangGraph.

## Sources

Read on 2026-12-26. Version dates are upload dates from PyPI.

- LangGraph: [1.0 announcement](https://www.langchain.com/blog/langchain-langgraph-1dot0), [release policy](https://docs.langchain.com/oss/python/release-policy)
- CrewAI: [changelog](https://docs.crewai.com/en/changelog), [flows](https://docs.crewai.com/en/concepts/flows), [checkpointing](https://docs.crewai.com/en/concepts/checkpointing) (search extract only)
- Microsoft Agent Framework: [overview](https://learn.microsoft.com/en-us/agent-framework/overview/), [releases](https://github.com/microsoft/agent-framework/releases); [1.0 announcement](https://devblogs.microsoft.com/agent-framework/microsoft-agent-framework-version-1-0/), [Build 2026 post](https://devblogs.microsoft.com/agent-framework/microsoft-agent-framework-at-build-2026-announce/) and [checkpoints](https://learn.microsoft.com/en-us/agent-framework/workflows/checkpoints) (search extracts only)
- Claude Agent SDK: [releases](https://github.com/anthropics/claude-agent-sdk-python/releases), [sessions](https://code.claude.com/docs/en/agent-sdk/sessions)
