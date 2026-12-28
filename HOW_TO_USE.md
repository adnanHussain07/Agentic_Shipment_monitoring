# How to build this project with Claude Code (Windows)

This guide is for you, not for Claude. Claude reads `CLAUDE.md`, `docs/PROJECT_SPEC.md`,
`docs/PROGRESS.md` and `docs/phases/*.md`.

## Why this structure

- **`CLAUDE.md`** is loaded automatically in every session, so Claude always knows the stack,
  the rules and the repo map.
- **Phase files** keep each session small and focused. Claude works best one phase at a time,
  with clear acceptance criteria.
- **`/phase` and `/review-phase`** are custom slash commands (in `.claude/commands/`). One builds,
  the other reviews independently.
- **The curriculum as Markdown** (`docs/curriculum/`) lets Claude cite exact sections instead of guessing.

How this differs from your teammates' repos:
- Every build in the document is covered: the Agent SDK build, the TypeScript raw loop, the CrewAI
  Crew and Flow, and both structured-output paths.
- Shared domain code lives once in `packages/core`, not copied into each week's folder.
- It uses Anthropic natively, so the cost section has real caching numbers.
- A bonus MAF + MCP phase lines up with your performance objective.

---

## 1. One-time setup (PowerShell)

```powershell
# Git for Windows and Docker Desktop: install from their websites if missing
winget install --id=astral-sh.uv -e          # Python package/env manager
winget install OpenJS.NodeJS.LTS              # Node 22.22+, 24.15+ or 26+ for promptfoo / MCP Inspector
irm https://claude.ai/install.ps1 | iex       # Claude Code native installer (skip if installed)
claude --version
```

You need an **Anthropic API key** (console.anthropic.com) only for live mode. Phases run in mock
mode by default, so you can start without one.

## 2. Create the repo

```cmd
mkdir C:\dev\shipment-monitoring-agents
cd C:\dev\shipment-monitoring-agents
git init
:: copy everything from this kit into the folder (CLAUDE.md, HOW_TO_USE.md, docs\, .claude\)
git add . && git commit -m "docs: project brief, spec, phases for claude code"
```

Create an empty GitHub repo and push now, so CI runs from Phase 00 onwards.

## 3. First session: sanity check

```cmd
cd C:\dev\shipment-monitoring-agents
claude
```

Paste this:

> Read CLAUDE.md, docs/PROJECT_SPEC.md and docs/PROGRESS.md, and skim docs/phases/. Don't write
> code yet. Summarise the project in 5 bullets, list the phases, and flag anything in the spec that
> is unclear, contradictory or likely outdated.

Fix any real issue it flags in the spec before you start.

## 4. The loop for every phase

| Step | You do |
|---|---|
| 1 | `git checkout -b phase-04` |
| 2 | In Claude: `/phase 04` |
| 3 | Read the plan. Check the library versions and deviations. Reply "approved" or adjust it |
| 4 | Let it work. Approve uv, git, docker and pytest commands ("don't ask again" for safe ones) |
| 5 | `/clear`, then `/review-phase 04`. A fresh context gives an honest review |
| 6 | "Apply the fixes from the review", then rerun the acceptance commands yourself |
| 7 | Push the branch, open a PR, let CI go green, merge |
| 8 | `/clear` before the next phase |

Tips:
- **Use plan mode** (Shift+Tab until it says *plan mode*) for the big phases: 04, 06, 09, 10 and 12.
- **Run `/clear` between phases.** `docs/PROGRESS.md` carries the state, not the chat.
- **Stay in mock mode** while building. Switch to `LLM_MODE=live` only for the steps that ask for
  real numbers: Phase 03 latency, Phase 05 tokens, Phase 07 live evals, Phase 10 benchmarks.
- If Claude drifts, say: *"Stop. Re-read the phase file and list which acceptance items are still failing."*
- If a phase goes badly, `git reset --hard` to the last commit and rerun `/phase` with tighter guidance.
- On cmd, set environment variables with `set LLM_MODE=mock`. In PowerShell, use `$env:LLM_MODE="mock"`.

## 5. Suggested schedule

| Week | Phases | Tag when done |
|---|---|---|
| 1 | 00, 01, 02, 03 | `week1-done` |
| 2 | 04, 05, 06 | `week2-done` |
| 3 | 07, 08, 09 | `week3-done` |
| 4 | 10, 11, 12 (+ 13 if time allows) | `v1.0.0` |

## 6. Things only you can do

- Add `ANTHROPIC_API_KEY` to `.env` locally, and as a GitHub Actions secret for the live eval job.
- Create a Langfuse Cloud free account and put its secret key and project ID in `.env` (Phase 08).
- Connect the MCP server to Claude Desktop and Claude Code, and take screenshots (Phase 06).
- Set up branch protection with the required checks (Phase 11).
- Read the write-ups (comparisons, checkpoints, `SECURITY_REVIEW.md`) and make sure you agree.
  You'll be defending them in a design review.
