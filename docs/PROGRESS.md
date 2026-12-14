# Progress Tracker

Claude updates this file at the end of every phase. Mirrors the curriculum's progress tracker,
plus deviations and decisions for the Week 4 `ARCHITECTURE.md` write-up.

Status values: `Not Started` · `In Progress` · `Done` · `Blocked`

## Phases

| Phase | Scope | Curriculum | Status | Commit / tag | Notes |
|---|---|---|---|---|---|
| 00 | Bootstrap: repo, uv workspace, core package, fixtures, mock LLM, CI skeleton | Setup | Not Started | | |
| 01 | Build 1 raw agent loop (Python, optional TS) + theory notes | 1.1–1.3 | Not Started | | |
| 02 | Build 2 Claude Agent SDK agent | 1.4 | Not Started | | |
| 03 | Structured outputs (strict vs instructor) + Week 1 write-ups + checkpoint | 1.5–1.8 | Not Started | | tag `week1-done` |
| 04 | Build 3 LangGraph multi-agent + Postgres + durable HITL | 2.1–2.3 | Not Started | | |
| 05 | Build 4 CrewAI Crew + Flow + comparison | 2.4, 2.6 | Not Started | | |
| 06 | MCP server + 3 clients + graph uses MCP + Week 2 write-ups + checkpoint | 2.5–2.8 | Not Started | | tag `week2-done` |
| 07 | Build 5 eval suite (promptfoo + DeepEval, 25+ golden cases) | 3.1–3.3 | Not Started | | |
| 08 | Build 6 observability (OTel GenAI + Langfuse, trace-only debugging) | 3.4 | Not Started | | |
| 09 | Build 7 security review + controls + Week 3 write-ups + checkpoint | 3.5–3.8 | Not Started | | tag `week3-done` |
| 10 | Build 8 container, caching, routing, concurrency, streaming, kill-resume | 4.1–4.2 | Not Started | | |
| 11 | Build 9 CI/CD with eval-gated shadow/canary rollout | 4.3 | Not Started | | |
| 12 | Capstone integration, API, Shipment Desk UI, README/ARCHITECTURE, decision framework, final checkpoint | 4.4–4.6 | Not Started | | tag `v1.0.0` |
| 13 | Bonus: Microsoft Agent Framework agent over our MCP server | — | Not Started | | |

## Curriculum activity tracker (from the document)

| # | Activity | Hrs | Status | Evidence (path) |
|---|---|---|---|---|
| 1.1 | Theory: ReAct pattern & agent-loop internals | 4 | Not Started | |
| 1.3a | Build 1: raw loop — Python | 2 | Not Started | |
| 1.3b | Build 1: raw loop — TypeScript | 2 | Not Started | |
| 1.4 | Build 2: Claude Agent SDK | 4 | Not Started | |
| 1.5 | Structured outputs: strict + instructor/Pydantic | 4 | Not Started | |
| 1.6 | Platform comparison write-up | 1 | Not Started | |
| 1.7 | Industry variations reflection | 1 | Not Started | |
| 1.8 | Week 1 checkpoint | 1 | Not Started | |
| 2.1 | Theory: memory & multi-agent orchestration | 4 | Not Started | |
| 2.3 | Build 3: LangGraph (StateGraph + Postgres + HITL) | 4 | Not Started | |
| 2.4 | Build 4: CrewAI (Crew + Flow) | 3 | Not Started | |
| 2.5a | Custom MCP server (schema, transports, auth, errors) | 3 | Not Started | |
| 2.5b | Test MCP server vs Inspector, Claude Code, Claude Desktop | 2 | Not Started | |
| 2.6 | Platform comparison (orchestration) | 1 | Not Started | |
| 2.7 | Industry variations | 1 | Not Started | |
| 2.8 | Week 2 checkpoint | 1 | Not Started | |
| 3.1 | Theory: testing pyramid & lethal trifecta | 3 | Not Started | |
| 3.3 | Build 5: eval suite | 4 | Not Started | |
| 3.4 | Build 6: observability | 4 | Not Started | |
| 3.5 | Build 7: security review | 5 | Not Started | |
| 3.6 | Tooling comparison | 1 | Not Started | |
| 3.7 | Industry variations | 1 | Not Started | |
| 3.8 | Week 3 checkpoint | 1 | Not Started | |
| 4.1 | Theory: deployment, CI/CD gating, cost/latency | 3 | Not Started | |
| 4.2 | Build 8: containerize, caching, routing, concurrency | 4 | Not Started | |
| 4.3 | Build 9: CI/CD eval-gated rollout | 4 | Not Started | |
| 4.4a | Capstone end to end | 6 | Not Started | |
| 4.4b | Capstone docs | 2 | Not Started | |
| 4.5 | Decision-framework reflection | 1 | Not Started | |
| 4.6 | Final checkpoint | 1 | Not Started | |

## Measured numbers (fill in as you go — these feed the write-ups and README)

| Metric | Value | Where measured |
|---|---|---|
| Raw loop vs SDK: lines of code | | Phase 02 |
| Strict vs instructor: p50 latency, retries on bad input | | Phase 03 |
| LangGraph vs CrewAI Crew vs Flow: LOC, time-to-correct, tokens per triage | | Phase 05 |
| Golden-case pass rate (mock / live) | | Phase 07 |
| Tokens & cost per triage: before caching / after caching | | Phase 10 |
| Cost per 100 triages: strong-only vs routed | | Phase 10 |
| Parallel vs sequential tool calls: wall-clock | | Phase 10 |

## Deviations from the curriculum

Record every place the real library API or a decision differs from the document, with the reason.

| Phase | Curriculum said | What we did | Why |
|---|---|---|---|

## Open questions / manual steps for the developer

-
