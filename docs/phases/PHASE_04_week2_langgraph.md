# Phase 04 — Week 2, Build 3: multi-agent system in LangGraph

**Curriculum:** 2.1, 2.2, 2.3 · **Spec:** §2, §3

## Goal
The production orchestration core: a supervisor routing to three carrier specialists, shared
memory, and a human-approval interrupt that **survives a process restart** via Postgres.

## Before coding
Verify current LangGraph APIs (`StateGraph`, `add_conditional_edges`, `interrupt`, `Command`,
`PostgresSaver` / async variant, `thread_id` config). The curriculum notes `Interrupt` lost
fields in v0.4 — don't follow older tutorials.

## Tasks
1. `app/graph/state.py` — `TriageState` (TypedDict or Pydantic) per curriculum 2.3, reusing
   `ExceptionEvent`/`TriageResult` from core; `carrier_findings` with an append reducer; plus
   `trace_id`, `tainted: bool`, `model_used`, `usage`.
2. `app/graph/supervisor.py` — `route_to_carrier`: a **plain conditional-edge function** (no LLM).
3. `app/graph/carrier_agents.py` — `dhl_agent`, `maersk_agent`, `regional_agent`: each a scoped
   LLM tool loop with a carrier-specific system prompt (`packages/core/src/shipdesk_core/prompts/*.md`) and only the tools
   it needs; returns a validated `TriageResult` (reuse the Phase 03 strict path).
   Prompts encode carrier quirks (e.g. HE around Lunar New Year for Maersk/CN, driver rest rules for regional).
4. `app/graph/approval.py` — `human_approval_node` using `interrupt(...)` only for
   `recommend_reroute`; resume with `Command(resume={"decision": "approved"|"rejected", "by": ...})`.
5. `app/graph/checkpointer.py` — factory for `postgres | sqlite | memory` from settings; Postgres default.
6. `app/graph/build_graph.py` — assemble START → route → carrier → human_approval → END.
7. **Long-term memory (2.1 type 2):** `app/memory/store.py` — a simple cross-run store
   (Postgres table or LangGraph store) of prior verdicts per shipment/pattern, read by specialists
   ("this pattern was a false positive last time"). Keep it small; document the three memory types
   and where each lives in `docs/notes/week2_theory.md` (plus the 4 orchestration patterns).
8. `app/cli.py` — `run --shipment SH-0007` (prints thread_id, pauses on reroute) and
   `resume --thread <id> --decision approved`.
9. **Restart proof:** `scripts/prove_restart.py` — starts a run in a subprocess until interrupt,
   kills the process, resumes from a **new process** with the same `thread_id`, asserts the final
   state contains the human decision. Runs in mock mode against Docker Postgres.
10. Tests: routing table, each carrier node in mock mode, interrupt only on reroute, restart proof
    as an integration test (`@pytest.mark.integration`, needs Postgres).

## Acceptance
```
docker compose up -d postgres
uv run poe check
uv run python scripts/prove_restart.py     # prints PASS
```

## Update
`docs/PROGRESS.md` rows 2.1, 2.3, phase 04. README map.

## Commit
`feat(week2): langgraph supervisor, carrier specialists, durable postgres hitl`
