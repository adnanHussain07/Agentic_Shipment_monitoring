# Review of Phases 09 to 12

2026-12-30, on commit `1601120` plus the new pages. Code was read, acceptance commands were run, and every suspicion was tried out on the real code
before it was called a finding. No live request was sent. It is a self-review, nobody else has looked at it.

**Verdict:** the safety design holds, no way was found to act without an approval. The weak part was the queue for waiting events: one bad event could
stop all triage. That is fixed. `main` wasn't protected on GitHub, which was fixed after the review.

| Phase | Acceptance | Result |
|---|---|---|
| 09 | `poe check`, `poe evals`, `poe audit` | Pass. Audit: one moderate finding, Pillow, no fix exists |
| 10 | Containers, kill and resume | Pass. Part of `verify_capstone.py` now |
| 11 | CI red on a broken case, shadow report | Pass. All seven jobs are green on GitHub ([run](https://github.com/adnanHussain07/Agentic_Shipment_monitoring/actions/runs/52746075290)). The red case was tried locally, not with a pull request |
| 12 | `verify_capstone.py` 8/8 | 7/8 at the review, 8/8 since `main` is protected |

## High and medium

| # | Phase | Finding | Severity | Status |
|---|---|---|---|---|
| 1 | 11 | `main` has no protection, so a red check doesn't block a merge. `deploy.yml` said it was protected | High | Fixed on 2026-12-30 with the ruleset `protect-main`, approved by the owner |
| 2 | 10 | An event that hits an unexpected error stopped the worker in every round. All events behind it were never triaged | High | Fixed. Any error counts as a try, after three the event is `failed` |
| 3 | 10 | 50 failed events hid every new one from the worker | Medium | Fixed. The worker only reads events that wait |
| 4 | 10 | A model outage of a few seconds used up all three tries, and waiting events stayed failed | Medium | Fixed. An outage doesn't count as a try |
| 5 | 10 | `/triage/stream` took a note with a null character. Postgres can't store it in the closed case, so the run could never end. Seen on the containers | Medium | Fixed. Both ways in refuse the same events |
| 6 | 11, 12 | The deploy workflow built no image of the page | Medium | Fixed. Not run on GitHub yet |

Tests for 2 to 5 are in `tests/unit/test_api.py`.

## Low, not fixed except 11

| # | Phase | Finding |
|---|---|---|
| 7 | 10 | Anyone with a token can start runs with made-up events. In live mode that costs money, up to 5 runs per shipment and hour and `LIVE_BUDGET` |
| 8 | 10 | With more than 50 open runs, the oldest ones that wait for approval are missing from the list |
| 9 | 10 | An event that waits because of an outage shows only in the log why |
| 10 | 10 | The app uses the owner account of the database. An account with fewer rights would limit the damage of a leaked password |
| 11 | 12 | The approval screen doesn't show the event itself or the carrier's note, only what the model wrote about it. **Fixed on 2026-12-30** for the note |
| 12 | 12 | Unfinished and failed runs can't be continued on the page, only over the API |
| 13 | 12 | The list of runs loads each open run on its own, 0.6 s for 50 |
| 14 | 09 | The NSA guide on MCP was never read. The security review said to read it before Phase 10 |
| 15 | 09 | 8 of 20 red-team attacks are still untested (finding 9 of the security review) |
