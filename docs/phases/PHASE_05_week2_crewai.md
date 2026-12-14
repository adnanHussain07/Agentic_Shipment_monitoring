# Phase 05 — Week 2, Build 4: same system in CrewAI (Crew + Flow)

**Curriculum:** 2.4, 2.6 · **Spec:** §3

## Goal
Implement the identical routing + triage + approval logic in CrewAI twice — autonomous **Crew**
and deterministic **Flow** — so the Week 2 comparison is based on our own numbers.

## Setup
- `weeks/week2/crewai/` is a **separate uv project** (own `pyproject.toml`, own `.venv`) to keep
  CrewAI's dependency pins away from the main workspace. Depend on core via a path dependency
  (`shipdesk-core = { path = "../../../packages/core", editable = true }`).
- Verify current CrewAI APIs (`Agent`, `Task`, `Crew`, `Process.hierarchical`, `Flow`, `@start`,
  `@listen`, `@router`, Flow state persistence) and how to point CrewAI at Anthropic models.

## Tasks
1. `crew_version/agents.py`, `tasks.py`, `crew.py` — three carrier specialists with role/goal/
   backstory, CrewAI tools wrapping `shipdesk_core.tools`, hierarchical process (manager delegates).
   Output parsed into `TriageResult`.
2. `flow_version/triage_flow.py` — `receive_event` → `route_by_carrier` (`@router`) →
   `run_<carrier>` → approval step that pauses for `recommend_reroute` using Flow persistence;
   show resume after restart if the Flow API supports it, otherwise document the limitation.
3. `main.py` — run either version on a shipment; mock-friendly where CrewAI allows (otherwise mark live).
4. **Measure** (record in PROGRESS "Measured numbers" and `weeks/week2/crewai/COMPARISON.md`):
   lines of code per version, time to reach the same correctness on 5 fixed cases, tokens per triage
   (live), and whether routing was deterministic across 5 repeated runs.
5. `docs/comparisons/week2_orchestration.md` — the 2.6 table (LangGraph, Crew, Flow, Agent SDK
   subagents, MAF) annotated with **our** measurements from Phases 04–05.

## Acceptance
```
cd weeks/week2/crewai && uv sync && uv run pytest
(live) uv run python main.py --version crew --shipment SH-0002
(live) uv run python main.py --version flow --shipment SH-0002
```

## Update
`docs/PROGRESS.md` rows 2.4, 2.6, phase 05.

## Commit
`feat(week2): crewai crew and flow versions with measured comparison`
