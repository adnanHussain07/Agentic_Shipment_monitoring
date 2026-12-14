---
description: Plan and implement one curriculum phase (usage: /phase 04)
argument-hint: <phase number, e.g. 04>
---

We are working on phase **$ARGUMENTS** of this project.

1. Read `CLAUDE.md`, then the phase file `docs/phases/PHASE_$ARGUMENTS_*.md`, then every
   curriculum section it cites in `docs/curriculum/AI_Agent_Developer_Track.md`, then the parts of
   `docs/PROJECT_SPEC.md` it references, then `docs/PROGRESS.md`.
2. Check the current state of the repo (what earlier phases already built) so you reuse it.
3. Post a short plan: files to create/change, libraries and versions you will install, which
   third-party APIs you will verify and how, risks, and any question that genuinely needs my
   decision. Then **stop and wait for my approval**.
4. After approval, implement the phase. Verify third-party APIs against the installed packages
   before relying on curriculum snippets. Keep `LLM_MODE=mock` working.
5. Run every acceptance command in the phase file plus `uv run poe check`. Fix until green.
6. Update `docs/PROGRESS.md` (status, measured numbers, deviations) and the README curriculum map.
7. Make small Conventional Commits (do not push). Finish with a summary: what was built, how to
   run it, deviations from the curriculum, and anything I must do by hand.
