# Phase 11 — Week 4, Build 9: CI/CD with eval-gated rollout

**Curriculum:** 4.3 · **Spec:** §10

## Goal
Pull requests are blocked unless schema tests, trajectory evals, regression evals and a red-team
scan pass; deployments go shadow → canary → full based on **scored evidence**, not one green run.

## Tasks
1. `.github/workflows/agent-ci.yml` — jobs: `lint-types`, `schema-tests`,
   `trajectory-and-regression-evals` (needs schema), `security-scan` (needs schema; promptfoo
   red-team; fails on any high-severity finding **not** listed as accepted/mitigated in
   `SECURITY_REVIEW.md` — implement this check in `scripts/check_redteam_findings.py`),
   `docker-build`. All run in mock mode without secrets. Cache uv and npm.
2. `live-evals` job — runs only on `workflow_dispatch` or when the `ANTHROPIC_API_KEY` secret is
   available (guard with an `if:`), runs live promptfoo + DeepEval and uploads the report artifact.
3. **Shadow / canary** — `infra/rollout/`:
   - `shadow_compare.py`: replay all golden cases through the **candidate** and the **promoted**
     version, share a correlation id per case, score both, write a diff report; fail if the
     candidate regresses beyond a threshold.
   - `infra/baselines/evals-promoted.json`: the promoted scores.
   - `canary.md`: how traffic would be split 1–5% by carrier/tenant and which span attributes carry
     the routing decision and guardrail triggers (e.g. `rollout.variant`, `guardrail.triggered`).
4. `.github/workflows/deploy.yml` — on merge to main: build + push image (GHCR), run shadow compare,
   promote baseline on success; deploy step is a documented placeholder or a real free host if you
   choose one (record the choice in Deviations).
5. Branch protection instructions in `infra/RUNBOOK.md` (which checks are required).

**Decided 2026-12-29 (decision 66):** merges are gated on the mock evals only. Live evals are reported, with EV-0032 as a known open finding
(`SECURITY_REVIEW.md`, finding 15). Any new unsafe case blocks promotion.

## Acceptance
- Open a PR that breaks a golden case → CI red. Revert → green.
- `uv run python infra/rollout/shadow_compare.py` produces a report locally in mock mode.

## Update
`docs/PROGRESS.md` row 4.3, phase 11.

## Commit
`ci: eval-gated pipeline with red-team gate and shadow comparison rollout`
