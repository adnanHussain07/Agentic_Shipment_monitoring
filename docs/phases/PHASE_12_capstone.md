# Phase 12 — Capstone integration, UI and portfolio documentation

**Curriculum:** 4.4, 4.5, 4.6 · **Spec:** §8, §9

## Goal
Everything works end to end, is demoable in five minutes, and the README alone convinces a hiring
engineer. Verify all eight capstone requirements explicitly.

## Tasks
1. **End-to-end verification** — `scripts/verify_capstone.py`: in mock mode against compose,
   checks each of the 8 requirements in spec §9 and prints a PASS/FAIL table (ingest via MCP,
   routing to 3 carriers, schema-valid result, durable reroute interrupt across restart, single
   trace id across hops, CI workflow present with required jobs, container with external state,
   benchmark numbers present).
2. **Shipment Desk UI** — `app/ui/` (Streamlit), pages:
   - *Run agent*: pick a shipment/event → stream progress → result card (action, confidence,
     reasoning, evidence, model used, tokens/cost, trace link) → Approve/Reject for reroutes.
   - *Cases*: open/paused/closed cases with thread ids; resume.
   - *Evals*: latest report (pass rate by category) and baseline diff.
   - *Costs*: benchmark charts (before/after caching, routed vs strong-only).
   The UI only talks to the FastAPI API. Add it to compose as `ui`.
3. **`README.md`** (rewrite fully), written for someone who reads nothing else:
   problem statement (from 1.2/2.2, full context) · features · architecture diagram (Mermaid) ·
   quick start for Windows and macOS/Linux (mock mode in 3 commands, then live) · **curriculum map
   table** with links to every path (spec §8) · framework choice and why (link to our comparison
   data) · eval suite summary + current pass rate · security summary + link · before/after cost
   numbers · MCP client setup · screenshots/GIF of the UI · repo structure · roadmap.
4. **`ARCHITECTURE.md`** — component responsibilities, state model, the three memory types, data
   flow for one event, trust boundaries, durability model, routing/caching design, failure modes
   and how each is handled, and the framework decision with evidence from Phases 02–06.
5. `docs/comparisons/decision_framework.md` — the 4.5 five-question framework as a reusable
   checklist, then applied to LangGraph, CrewAI, Claude Agent SDK and MAF with our evidence.
6. `docs/checkpoints/week4.md` — answer every 4.6 item with evidence links.
7. Final pass: update `SECURITY_REVIEW.md` for the full system, fill every PROGRESS row, make
   README map statuses "done".

## Acceptance
```
docker compose up -d --build
uv run python scripts/verify_capstone.py      # 8/8 PASS
uv run poe check && uv run poe evals
git tag v1.0.0   (after review)
```

## Commit
`feat(capstone): end-to-end verification, shipment desk ui, portfolio docs`
