# Phase 13 — Bonus: Microsoft Agent Framework agent over our MCP server

**Skipped on 2026-12-30.** Nothing was built, the text below is the old plan.

**Curriculum:** 1.6 / 2.6 (MAF column), 4.5 question 5 (protocol-level interop)

## Goal
Prove "write once, connect anywhere": a triage agent built on **Microsoft Agent Framework
(Python)** that uses **our unchanged MCP server** over Streamable HTTP with an OAuth token and
returns the same `TriageResult`. This turns the MAF column of the comparison tables into first-hand
evidence.

## Setup
- `weeks/bonus/maf_agent/` as a **separate uv project**, path dependency on `shipdesk_core`.
- Verify the current MAF Python package name, its Anthropic (or Azure OpenAI) chat client, and its
  MCP tool integration for Streamable HTTP before coding. Record versions and any gaps.

## Tasks
1. `agent.py` — a single MAF agent with the triage system prompt, MCP tools from our server
   (HTTP + bearer token from the Phase 06 issuer), structured output validated into `TriageResult`.
2. Optional: a small MAF **Workflow** (graph mode) mirroring route → specialist → approval, to
   compare against LangGraph.
3. `README.md` — how to run, what was reused unchanged (MCP server, schemas, fixtures, golden
   cases), and a short comparison vs LangGraph: lines of code, durability/checkpoint story,
   how approvals would work, observability (does it emit OTel natively?).
4. Run 5 golden cases through it (live) and record the pass rate next to the LangGraph numbers.
5. Add a MAF row with **our** evidence to `docs/comparisons/decision_framework.md`.

## Acceptance
```
cd weeks/bonus/maf_agent && uv sync
(live, MCP server running on http) uv run python agent.py --shipment SH-0002
```

## Commit
`feat(bonus): microsoft agent framework agent reusing the mcp server`
