# CLAUDE.md — shipment-monitoring-agents

Read this file at the start of every session. It is the standing brief for this repository.

## What this project is

A single Python repository that implements **every build, write-up and checkpoint** of the
4-week "AI Agent Developer Track" (`docs/curriculum/AI_Agent_Developer_Track.md`) and ends in a
production-grade capstone: a multi-carrier **shipment-exception triage system**.

- Exception events (EDI 214 style) arrive → a supervisor routes them to a carrier specialist
  (DHL / Maersk / regional ground) → the specialist gathers evidence via MCP tools → returns a
  schema-validated `TriageResult` → any `recommend_reroute` (and `notify_customer` on a tainted run)
  pauses for **durable human approval** → an executor node runs the action.
- Everything is traced (OpenTelemetry → Langfuse), evaluated (promptfoo + DeepEval), security
  reviewed, containerised, cost-optimised (prompt caching + model routing) and CI-gated.

The repo must tell the *whole story* of the curriculum: a reader should be able to map every
section of the document to code, a write-up, or a proof. `docs/PROJECT_SPEC.md` holds the full
spec and the section→path map. `docs/PROGRESS.md` is the live tracker.

## How we work (rules for you, Claude)

1. **One phase at a time.** Work comes from `docs/phases/PHASE_XX_*.md`. Before coding, read:
   that phase file → the curriculum sections it cites → `docs/PROJECT_SPEC.md` (relevant parts).
   Do not start the next phase unless asked. Work goes week by week: Week 1 = 00–03, Week 2 = 04–06,
   Week 3 = 07–09, Week 4 = 10–12 (+13). Where a phase file disagrees with `docs/PROJECT_SPEC.md`
   or the Decisions table in `docs/PROGRESS.md`, the spec and the decision win.
2. **Plan before you build.** For each phase, first post a short plan (files to create/change,
   libraries + versions, open questions). Wait for approval if a decision is ambiguous or costly.
3. **Verify every third-party API before using it.** The curriculum's snippets were written
   mid-2026 and some are approximate (it says so itself). After installing a library, check the
   real surface (`uv pip show <pkg>`, read the installed package source / docstrings, or the
   official docs) and adapt. Note every deviation from the curriculum in the phase's
   "Deviations" section of `docs/PROGRESS.md`.
4. **Mock mode must always work.** `LLM_MODE=mock` runs the whole system offline with
   deterministic, scripted model responses (no API key, no cost). Every test that does not need
   a real model must pass in mock mode. Live-model tests are marked `@pytest.mark.live`.
5. **Definition of done** for a phase = every acceptance command in the phase file passes,
   `uv run poe check` (lint + types + tests) is green, docs listed in the phase are updated,
   `docs/PROGRESS.md` is updated, and you report a short summary (what was built, how to run
   it, deviations, anything I must do manually such as adding a key).
6. **Small, reviewable commits** using Conventional Commits, e.g.
   `feat(week2): langgraph supervisor with postgres checkpointer`. Do not push unless asked.
7. **Never** commit secrets, never hardcode keys, never disable TLS verification, never write
   real customer data. Fixtures are synthetic.
8. If something in the curriculum is impossible or clearly outdated (e.g. a package was renamed),
   stop, explain the options briefly, recommend one, and continue with the recommendation unless
   it changes scope.

## Live runs and budget

- Before **any** live run, state the provider, model, request count and estimated cost, and wait for
  an OK. This includes tests marked `live`.
- Live runs outside the Agent SDK use `LLM_PROVIDER=anthropic` with `claude-haiku-5-5` by default.
  A triage costs about $0.001, so the API credit covers the project. OpenRouter is optional: use it
  only when asked.
- Every live Anthropic call uses `claude-haiku-5-5`, `MODEL_STRONG` and `MODEL_JUDGE` included, until
  told otherwise. Sonnet only where a measurement needs a model comparison (Phase 10 routing); prefer
  measured Haiku tokens and a calculated Sonnet cost, and say which numbers are which.
- **Every live request is logged with the reason it was necessary, in every phase.** Live clients only come from
  `get_client` or `metered_client` with a `Purpose` (run name, reason for the run, case, step, reason per request).
  The meter writes to `docs/live_calls/calls.jsonl` and enforces `LIVE_BUDGET` in `shipdesk_core/metering.py`. No reason or
  no room means no request. Never send a live request around it, and never edit the log by hand.
- When a phase starts, set `LIVE_BUDGET` to what was approved for it.
- After every live run: add a line to the live-spend log in `docs/PROGRESS.md`, run `uv run poe live-calls`, and commit the log,
  `docs/LIVE_CALLS.md` and the results together. The two must agree, a test checks it. No prompts, answers, keys or customer data in
  the log. If a detail wasn't recorded, write "not recorded", never an estimate. API credit is about $4 in total.
- Check that Haiku 5.5 supports what a phase needs and record it under "Model policy" there.
- Claude-only features (strict tool use, prompt caching, Agent SDK) must fail with "requires
  LLM_PROVIDER=anthropic" on another provider, never silently. Use `require_anthropic` outside the client.
- Logs and spans record the provider and the model.

## Environment

- Developer machine: **Windows** (cmd / PowerShell), Docker Desktop, Git for Windows.
  All scripts must be cross-platform: prefer Python scripts run via `uv run` or `poe` tasks over
  bash-only scripts. If the curriculum asks for a `.sh` file, add it **and** a Python equivalent.
- Python **3.12**, managed with **uv**. Node 24.15+ only for promptfoo, MCP Inspector and the
  minimal TypeScript raw loop (Phase 01).
- Use `pathlib` for paths, never hardcoded `/` or `\\` separators.

## Stack (decided — do not swap without asking)

| Concern | Choice |
|---|---|
| Models | Anthropic API (`anthropic` SDK). IDs come from env: `MODEL_FAST`, `MODEL_STRONG`, `MODEL_JUDGE`; builds get them from `Settings.model_for(tier)` |
| LLM provider | `LLM_PROVIDER=anthropic` (default) or `openrouter` (optional, free models, same client). Not for the Agent SDK |
| Raw loop | `anthropic` Messages API (Python); minimal TS parity, loop only, with `@anthropic-ai/sdk` |
| Agent SDK | `claude-agent-sdk` (Python), `SDK_AUTH=subscription` (default) or `api_key` |
| Structured output | Pydantic v2 + native strict tool use, and `instructor` |
| Orchestration (production) | LangGraph + `langgraph-checkpoint-postgres` |
| Orchestration (comparison) | CrewAI (Crew + Flow) — isolated project, own venv |
| Tools | MCP Python SDK (`mcp`), server in `app/mcp_server/` |
| Evals | promptfoo (via `npx`, Python provider) + DeepEval (pytest) |
| Observability | OpenTelemetry SDK + GenAI semantic conventions → Langfuse (OTLP) + JSONL fallback |
| API | FastAPI + uvicorn (SSE streaming) |
| UI | Streamlit "Shipment Desk" |
| Storage | Postgres 16 (checkpoints, cases); SQLite allowed only as a dev fallback |
| Container / CI | Docker + docker compose, GitHub Actions |
| Quality | ruff (lint + format), mypy (app + core), pytest, poethepoet task runner |
| Bonus | Skipped (Phase 13): Microsoft Agent Framework |

## Repository map (target)

```
packages/core/        shipdesk_core: schemas, settings, fixtures loader, tool impls, LLM factory (live|mock), redaction
fixtures/             synthetic shipments, customs calendar, carrier scorecards, sample events
weeks/                learning builds that are NOT part of production (raw loop, Agent SDK, structured outputs, CrewAI)
app/                  production system: graph/, mcp_server/, api/, ui/, routing.py, caching.py, concurrency.py
evals/                promptfoo/, deepeval/, golden_cases/, run_evals.py
observability/        otel_config.py, instrumentation, bug-injection demo
infra/                RUNBOOK.md, rollout scripts, baselines
docs/                 curriculum, spec, progress, phases, comparisons/, checkpoints/, industry_variations.md
tests/                schema/, unit/, integration/
```

Shared domain code lives **only** in `packages/core`. Week builds and `app/` import from it;
never copy-paste schemas or tool implementations between folders.

## Commands (keep this list current as you add tasks)

```
uv sync                         # install root workspace
uv run poe check                # ruff + mypy + pytest (mock mode)
uv run poe test                 # pytest only
uv run poe lint                 # ruff check + format check
uv run poe types                # mypy (strict)
uv run poe fmt                  # ruff format + fix
uv run python -m scripts.setup_env   # makes the database password in .env, once
docker compose up -d postgres   # local Postgres
docker compose up -d --build    # page on 127.0.0.1:8501, API on 127.0.0.1:8000, MCP server and Postgres
uv run python -m app.ui         # the page without a container, needs the API (Phase 12)
docker compose exec api python -m app.api.users add --name <name> --approver   # prints an API token once
uv run python -m scripts.prove_kill_resume                  # kill the API container while a run waits, then approve it
uv run python -m scripts.verify_capstone                    # the 8 capstone checks on the running containers, asks GitHub about main
uv run python -m scripts.bench_cost                         # caching and routing, --live costs money
uv run python -m scripts.bench_latency                      # lookups side by side, no model
uv run poe evals                # all eval layers in mock mode (npm ci in evals/promptfoo first)
uv run python -m evals.redteam all   # red team with scripted answers, write|run|report with --live costs money, obey runs the seen attacks on a model that obeys them
uv run poe live-calls            # write docs/LIVE_CALLS.md from the log of live requests
uv run poe shadow               # compare this version with the promoted one, --promote makes it the baseline (Phase 11)
uv run python -m scripts.check_redteam_findings   # fails on an attack that got through, after `evals.redteam obey`
uv run poe audit                # known vulnerabilities in every lockfile, asks osv.dev and npm
uv run poe integration          # tests on Postgres, own database (agentdb_test)
uv run python scripts/prove_restart.py                      # kill a paused run, resume elsewhere
uv run python -m app.cli run --shipment SH-0007             # triage graph (Phase 04)
uv run python -m app.cli resume --thread <id> --decision approved --by <name>
uv run python -m app.cli continue --thread <id>             # finish a run a crash or an error stopped
uv run python -m weeks.week1.raw_loop.python.agent --shipment SH-0003   # raw loop (Phase 01)
uv run python -m weeks.week1.sdk_agent.triage_agent --shipment SH-0001  # Agent SDK (Phase 02)
uv run python -m weeks.week1.sdk_agent.subagents              # permissions of SDK subagents (Phase 09), live uses the subscription
uv run python -m weeks.week1.structured.experiment          # strict vs instructor (Phase 03)
uv run python -m scripts.measure_langgraph                  # LangGraph side of the Week 2 comparison (Phase 05)
uv run python -m app.mcp_server.main --transport http       # MCP server, --transport stdio for local clients (Phase 06)
uv run python -m app.mcp_server.main --print-token          # 10-minute token for an MCP client
uv run python -m scripts.measure_mcp_latency                # one tool call in process, over stdio and HTTP
uv run python observability/inject_bug_demo.py               # one triage for the trace exercise (Phase 08), --live costs money
uv run python -m observability.show_trace <file> [trace_id] # print a trace as a tree, sending needs TRACE_EXPORT=langfuse
cd weeks/week2/crewai && uv sync && uv run pytest           # CrewAI project, own venv (Phase 05)
cd weeks/week2/crewai && uv run python main.py --version flow --shipment SH-0007   # or --version crew
cd weeks/week2/crewai && uv run python measure.py --version flow   # the five comparison cases, or --version crew
```

## Domain glossary

- **EDI 214 codes**: PU pickup, DE delay, AR arrived, DL delivered, RT rerouted, HE held at
  customs, AD ETA updated, XL exception/explain late. Plus synthetic `CC` = cold-chain breach.
- **Exception types**: `customs_hold`, `missed_scan`, `cold_chain`, `carrier_delay`, `other`.
- **Actions**: `no_action`, `notify_customer`, `escalate_carrier`, `recommend_reroute`,
  `needs_human_review`. The agent only recommends; a separate **executor** node runs actions.
  Approval is always required for `recommend_reroute`, and for `notify_customer` when the run is
  tainted.
- **Tainted**: an untrusted freeform field (scan `note`, event payload `notes`) is non-empty **and**
  was actually sent to the model. Stays set for the rest of the run.
- **Injection suspected**: `injection_suspected=true` always forces `needs_human_review`, in code.
- **Cascade**: a reroute creates a scan gap that looks like a new exception. The correct
  behaviour is to recognise it as a downstream effect, not to reroute again.
- **Lethal trifecta**: private data + untrusted content + an exfiltration path in one agent.

## Style

- Type hints everywhere, Pydantic v2 models for every boundary, no bare `dict` in public APIs.
- Small modules, pure functions where possible, dependency injection for the LLM client and
  stores so tests can swap in mocks.
- Structured errors (typed error models), never raw stack traces to the model or the client.
- Docstrings: one line on *why*, not what. README-level prose goes in `docs/`, not in code.
- Every write-up (comparisons, checkpoints, security review) cites the curriculum section and
  uses **our own measured numbers** (tokens, latency, lines of code, pass rates) where it asks for them.
