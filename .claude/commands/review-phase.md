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
- Save the same findings to `docs/reviews/phase_XX.md` (XX = the two-digit phase number, e.g.
  `phase_05.md`). Create the folder if needed and replace an older review of the same phase. Start with
  the date and the commit you reviewed (`git rev-parse --short HEAD`), then the table, then the
  list of fixes, numbered so I can refer to them.
- That file is the only one you may write in this command. Do not change code, tests or other docs,
  and do not commit. List the fixes; I will ask you to apply them.
