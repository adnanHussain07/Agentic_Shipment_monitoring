# Runbook

## Run it locally

```
uv sync
uv run python -m scripts.setup_env         # makes the database password in .env
docker compose up -d --build               # page on http://127.0.0.1:8501, API on http://127.0.0.1:8000
docker compose exec api python -m app.api.users add --name "Your Name" --approver
```

The last command prints a token, once. Sign in with it on the page, or send it to the API as `Authorization: Bearer <token>`. Without `--approver` the person can start and read runs, but
not decide.

| Call | What it does |
|---|---|
| `POST /ingest` | Stores an event, a worker triages it within seconds |
| `POST /triage/stream` | Triages an event now and streams the progress |
| `GET /triage/{id}` | One run |
| `POST /triage/{id}/resume` | `{"decision": "approved"}` or `rejected`, approvers only. The name comes from the token |
| `POST /triage/{id}/continue` | Finishes a run that an error stopped |
| `GET /cases` | Waiting events, open runs, closed cases |
| `GET /samples`, `POST /samples/{event_id}/stream` | The made-up events, and a run with one of them. Refused in live mode |
| `GET /evals`, `GET /costs` | Saved results of the live evals and the cost benchmark |
| `GET /me` | Name of the token's owner, and whether they can decide |
| `GET /healthz` | No token needed |

**The page** lists all runs and shows one run with its approval. The token stays in the memory of the page's server, so reloading signs you out. It only
uses the API above. Without containers: `uv run python -m app.ui`, with `SHIPDESK_API_URL` if the API isn't on port 8000. It also starts sample
runs (mock mode only) and shows the saved eval results and costs.

**Live mode costs money.** Set `API_LLM_MODE=live` and `API_LIVE_REASON` in `.env`. `LLM_MODE` has no effect on the container. Every request is
logged in `docs/live_calls` and stops at `LIVE_BUDGET`. On Linux, user 10001 needs write access to that folder.

## When something is wrong

| What you see | What to do |
|---|---|
| "still has the old default password" or "no database password" | `uv run python -m scripts.setup_env`, then `docker compose up -d` |
| An event has the status `failed` in `/cases` | It failed three times, outages not counted. Read `docker compose logs api`, fix the cause, then send it to `/triage/stream` |
| A run is `unfinished` | `POST /triage/{id}/continue`. It goes on after the last saved step |
| The model is down | Runs stop and stay open, events that were handed in wait. The strong model is never replaced by the fast one |
| A run goes to a person with `run_limit` | More than 5 runs for this shipment within an hour |

## Deploy by hand

There is no public deployment. Any host that runs containers works:

1. Build and push the image. Note its digest and deploy that, not a tag.
2. Use a managed Postgres 16. Set `DATABASE_URL`, `ANTHROPIC_API_KEY` and the MCP variables from `docker-compose.yml` as secrets of the host.
3. Keep the limits from the compose file: read-only file system, no capabilities, not root, an init process.
4. Put TLS in front of the page and the API. Both speak plain HTTP, and a token must never travel like that.
5. Only the page and the API get a public address. The MCP server and the database stay on the internal network.

## Rotate keys

| Secret | How |
|---|---|
| API token | Run `users add` with the same name, the old one stops working at once. `users remove` locks someone out. They expire after 90 days |
| Database password | Delete `POSTGRES_PASSWORD` from `.env` and choose a new one there. Then `ALTER ROLE agent PASSWORD '...'` in `docker compose exec postgres psql -U agent agentdb`, then `docker compose up -d` |
| MCP signing key and client secrets | `docker compose down`, `docker volume rm agentic_shipment_monitoring_mcp_auth`, `docker compose up -d`. New ones are made |
| `ANTHROPIC_API_KEY`, `LANGFUSE_SECRET_KEY` | New key at the provider, change `.env`, `docker compose up -d`, then revoke the old key |

## Back up and restore

Everything that matters is in Postgres.

```
docker compose exec postgres pg_dump -U agent -Fc -f /tmp/desk.dump agentdb
docker compose cp postgres:/tmp/desk.dump ./data/desk.dump
```

To restore, stop the API so nothing writes, then load the dump:

```
docker compose stop api mcp
docker compose cp ./data/desk.dump postgres:/tmp/desk.dump
docker compose exec postgres pg_restore -U agent -d agentdb --clean --if-exists /tmp/desk.dump
docker compose up -d
```

The dump holds shipment data and the hashes of API tokens. Runs that waited for approval wait again afterwards.

## Protect main

Done on 2026-12-30 with the ruleset `protect-main`, and `verify_capstone.py` checks it. It is under Settings → Rules → Rulesets and applies to admins too, so
nobody can push to `main` directly. (The capstone check starts runs of its own, so more than five within an hour hit the limit per shipment and fail. Wait, don't raise the limit.) If CI itself is broken and a fix has to get in, an admin can disable the ruleset there for a moment. The rules:

- Require a pull request before merging, with 0 approving reviews, and block force pushes.
- Require these checks, with branches up to date: `lint-types`, `schema-tests`, `unit-and-integration-tests`,
  `trajectory-and-regression-evals`, `security-scan`, `docker-build`, `crewai`.
- **Don't** require `live-evals`. It only runs by hand, so a merge would wait for it forever.

## Live evals on GitHub

1. Set `LIVE_BUDGET` in `shipdesk_core/metering.py` to what was approved. Without room the run stops.
2. Add the secret `ANTHROPIC_API_KEY`. Give the key a spending limit at the provider.
3. Actions → agent-ci → Run workflow, with a real reason. One round is about 70 requests and $0.04, plus 16 requests for the judge.
4. Download the artifact `live-evals`. Commit its request log and results, add the line to `docs/PROGRESS.md` and run `uv run poe live-calls`.

The step with the evals is red after any unsafe result, also the known one. The comparison after it decides about a promotion.

## Promote a version

After a merge, the `deploy` workflow compares, builds the image and pushes it to GHCR, tagged with the commit. It doesn't deploy anything. To make the
version the new baseline, take `evals-promoted.json` from the artifact `shadow` and open a pull request with it. By hand:

```
uv run poe shadow --promote                                   # scripted model only
uv run poe shadow --promote --live-runs <runs.jsonl>          # with a new live run as the baseline
```

Neither saves anything if the comparison is blocked.
