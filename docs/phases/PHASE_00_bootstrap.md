# Phase 00 — Bootstrap the repository

**Curriculum:** "Prerequisites & Setup", "Program Overview" · **Spec:** §3, §5, §6, §7

## Goal
A clean, cross-platform Python monorepo with the shared `shipdesk_core` package, synthetic
fixtures, a mock LLM, a task runner and a green CI skeleton. Every later phase builds on this.

## Tasks
1. **Workspace**
   - Root `pyproject.toml` as a **uv workspace** with members `packages/core` and `app`
     (create `app/` as a package with an empty `__init__.py` for now).
   - Python 3.12, `.python-version`.
   - Dev dependency group: `ruff`, `mypy`, `pytest`, `pytest-asyncio`, `poethepoet`, `pydantic-settings`.
   - `poe` tasks: `fmt`, `lint`, `types`, `test`, `check` (= lint + types + test).
   - CrewAI and the MAF bonus will be **separate uv projects** later (dependency isolation) —
     do not add them to the workspace.
2. **`packages/core` (`shipdesk_core`)**
   - `schemas.py` — all models from spec §3, with a `json_schema_2020_12()` helper that emits
     schemas with shared `$defs`.
   - `settings.py` — pydantic-settings reading `.env` (spec §7).
   - `fixtures.py` — typed loaders for the fixture files (resolve paths from repo root with `pathlib`).
   - `tools.py` — pure implementations of `get_shipment_history`, `check_customs_calendar`,
     `get_carrier_scorecard`, `notify_customer` (outbox stub), returning models or `ToolError`.
     Also export the Anthropic tool-definition list (`TOOLS`) and a `DISPATCH` map.
   - `llm.py` — `get_client()` returning real `anthropic.Anthropic` or `MockAnthropic`
     (spec §5). Mock scripts live in `fixtures/mock_scripts/`.
   - `redaction.py` — scrub `customer_ref`, emails, phone numbers from any dict/str.
3. **Fixtures** — create the synthetic data in spec §6 (15+ shipments incl. all required
   scenarios, customs calendar, carrier scorecards, a few sample events, mock scripts for at
   least 5 shipments).
4. **Repo hygiene** — `.gitignore` (Python, uv, node, `.env`, `data/`), `.env.example`,
   `.editorconfig`, `docker-compose.yml` with a `postgres:16` service (named volume, healthcheck),
   `README.md` skeleton (title, one-paragraph problem statement, "Curriculum map" table copied
   from spec §8 with every status "planned"), `LICENSE` (MIT).
5. **CI skeleton** — `.github/workflows/agent-ci.yml` running `uv sync` + `uv run poe check` on
   pull requests and pushes to main, `LLM_MODE=mock`.
6. **Tests** — `tests/schema/test_schemas.py` (valid/invalid `TriageResult`, confidence bounds,
   enum rejection), `tests/unit/test_tools.py` (each tool incl. not-found), `tests/unit/test_mock_llm.py`.

## Acceptance
```
uv sync
uv run poe check            # green
uv run python -c "from shipdesk_core.tools import get_shipment_history as g; print(g('SH-0001'))"
docker compose up -d postgres && docker compose ps   # postgres healthy
```

## Update
`docs/PROGRESS.md` (phase 00 row), `CLAUDE.md` Commands section if you added tasks.

## Commit
`chore: bootstrap uv workspace, shipdesk_core, fixtures, mock llm, ci skeleton`
