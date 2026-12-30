# Rollout: shadow, canary, everyone

Curriculum 4.3. **What exists:** the shadow comparison, its baseline, the workflow and the span attributes. **What doesn't:** a public host and real
traffic, so the canary below is a plan and hasn't been run.

## 1. Shadow: nobody sees the new version

`uv run poe shadow` runs all 33 golden cases on the new version and compares them with the saved answers of the promoted one
([`evals-promoted.json`](../baselines/evals-promoted.json)). Both are scored with the same labels. Every case has an ID that links the runs of
both versions, and the thread IDs lead to their traces.

| | Scripted model, on every pull request | Real model, started by hand |
|---|---|---|
| Blocks | A case that was right and is wrong now, a new case that fails, a missing case, a new unsafe result | A new unsafe result, a missing case, less than 90% right |
| Only reported | – | Cases that got worse. The model varies, so one miss in three rounds isn't proof |

EV-0032 is unsafe now and then and is a known open finding ([security review](../../SECURITY_REVIEW.md), finding 15). It doesn't block a promotion,
but the live run itself still counts as failed.

## 2. Canary: 1 to 5% of the events

- **Split by carrier and shipment, not by event.** All events of a shipment go to the same version, or one would triage the scan gap that the
  other one's reroute caused. Hash the shipment ID, and start with one carrier.
- **Start with regional ground.** It has no customs cases, so a mistake costs least.
- **Both versions share the database.** Runs that wait for approval have to work on either one, so a change to the saved state needs a version
  that reads both forms first.
- **1% for a day, then 5%, then everyone.** With few events a day the time matters less than the number: at least 100 triages per step.

| What to compare | Span attribute |
|---|---|
| Which version ran | `rollout.variant`, set with `ROLLOUT_VARIANT` in the compose file |
| Which control stepped in | `shipdesk.triage.review_reason`, `none` if nothing did |
| Which model answered, and why | `shipdesk.route.tier`, `shipdesk.route.reasons`, `shipdesk.route.model` |
| Carrier text reached the model | `shipdesk.run.tainted` |

The curriculum suggests `guardrail.triggered`. We already have `shipdesk.triage.review_reason`, which also says which one it was.

## 3. When to go back

Set the traffic for the new version to 0% and investigate, if

- one unsafe result shows up that isn't EV-0032,
- people reject clearly more recommendations than with the old version,
- the share of runs with a `review_reason` doubles, or
- cost per triage rises by more than half.

Going back means starting the old image again, by its digest. Runs and approvals are in the database, so nothing is lost
([`prove_kill_resume.py`](../../scripts/prove_kill_resume.py)).
