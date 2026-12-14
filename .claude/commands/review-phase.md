---
description: Independently review a finished phase against its acceptance criteria (usage: /review-phase 04)
argument-hint: <phase number>
---

Review phase **$ARGUMENTS** as a strict senior reviewer who did not write the code.

- Re-read `docs/phases/PHASE_$ARGUMENTS_*.md` and the curriculum sections it cites.
- Run every acceptance command yourself and report actual output.
- Check: every task done; no duplicated domain code outside `packages/core`; mock mode works;
  no secrets; tests meaningful (not just asserting mocks); docs and `docs/PROGRESS.md` updated;
  curriculum requirements met (quote the requirement for anything missing).
- Output a table: item · status (pass/fail/partial) · evidence · fix needed.
- Do not change code in this command — list the fixes; I will ask you to apply them.
