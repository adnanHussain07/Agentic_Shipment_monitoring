# Phase 10 — Week 4, Build 8: containerize, cache, route, parallelize

**Curriculum:** 4.1, 4.2 · **Spec:** §2, §9.7, §9.8

## Goal
The system runs in a hardened container with externalised state, and we can prove — with numbers —
that caching and routing cut cost and that parallel read-only tools cut latency.

## Before coding
Verify in the Anthropic docs: `cache_control` usage, minimum cacheable prompt length for the models
in `.env`, cache TTL options and pricing multipliers, and how cache read/write tokens are reported
in `usage`. Record the values you used and the date.

## Tasks
1. `docs/notes/week4_theory.md` — deployment shape follows state; CI/CD for non-deterministic
   systems; the four cost/latency levers in order.
2. **API** — `app/api/main.py` (FastAPI): `POST /ingest`, `POST /triage/stream` (SSE: node
   progress + partial reasoning, final validated `TriageResult`), `POST /triage/{thread_id}/resume`,
   `GET /cases`, `GET /healthz`. Streaming shows progress; actions only after validation.
3. **Caching** — `app/caching.py`: mark system prompt + tool definitions as cacheable; pre-warm
   on startup (`max_tokens=0` style request per the docs) so the first real request hits cache.
4. **Routing** — `app/routing.py`: cheap heuristic pre-classifier (no model call) → `MODEL_FAST`
   for clear-cut cases; escalate to `MODEL_STRONG` when uncertain, when the draft action is
   `recommend_reroute`, or when the shipment previously needed human review. Explicit fallback
   chain with a documented degraded mode — never a silent model swap. Record `model_used` in state + span.
5. **Concurrency** — `app/concurrency.py`: run read-only tool calls of a turn in parallel
   (`asyncio.gather`), side-effecting calls sequentially; configurable fan-out limit.
6. **Benchmarks** — `scripts/bench_cost.py` and `scripts/bench_latency.py` (live; a mock mode with
   synthetic usage for CI): tokens + cost per triage without/with caching; cost per 100 triages
   strong-only vs routed; wall-clock sequential vs parallel. Write results to
   `docs/benchmarks.md` and PROGRESS "Measured numbers".
7. **Container** — multi-stage `Dockerfile` (uv, without the `evals` group, non-root user, read-only root FS with tmpfs for
   scratch, healthcheck); `docker-compose.yml` with `api`, `mcp`, `postgres`, (optional) `ui`,
   resource limits (cpus/memory), internal network, env from `.env`.
8. **Kill-and-resume** — `scripts/prove_kill_resume.py`: start a reroute case via the API in
   compose, `docker compose kill api`, `docker compose up -d api`, resume via the API, assert the
   decision is applied. Works on Windows (use `subprocess` + docker CLI, no bash).
9. `infra/RUNBOOK.md` — run locally, deploy manually (any container host), rotate keys, restore.

## Acceptance
```
docker compose up -d --build
uv run python scripts/prove_kill_resume.py      # PASS
(live) uv run python scripts/bench_cost.py       # numbers written to docs/benchmarks.md
```

## Update
`docs/PROGRESS.md` rows 4.1, 4.2, measured numbers, phase 10.

## Commit
`feat(week4): fastapi sse api, prompt caching, model routing, parallel tools, hardened container`
