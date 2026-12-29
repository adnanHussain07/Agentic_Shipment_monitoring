# Shipment Monitoring Agents

Logistics teams get a constant stream of carrier status events. Most are routine. A few are real
problems, such as a shipment stuck at customs, a missing scan or a cold-chain breach. Others only
look like problems, such as a customs hold on a public holiday. This project triages those
exceptions across three carriers: DHL, Maersk and a regional ground carrier. It gathers the
evidence, returns a schema-validated recommendation, and waits for a person to approve costly
actions such as a reroute.

> Status: early build. The shared core package, the test data, the mock model client, the Week 1
> learning builds (a raw agent loop, the same agent on the Claude Agent SDK, and two ways to get
> structured output), the LangGraph triage graph with durable approval, the same system in CrewAI, the MCP server
> that gives the graph its tools, the eval suite, tracing, the security controls, an API in containers, a web page for approvals and the CI gates exist so far.
> There is no public deployment.
> All shipments, customers and carrier data here are synthetic.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Docker. uv installs Python 3.12 if it's missing.

```
uv sync
uv run poe check
uv run python -m scripts.setup_env       # makes a database password in .env
docker compose up -d postgres
uv run python -m app.cli run --shipment SH-0007
```

The last command triages a cold-chain breach, recommends a reroute and stops. It prints the command to
approve or reject it, which works from any terminal, also after a restart.

No API key is needed: the default `LLM_MODE=mock` replays scripted model answers. For live mode, copy
what you need from `.env.example` to `.env`, set `ANTHROPIC_API_KEY` and change `LLM_MODE` to `live`. Live calls use Claude
Haiku 5.5 by default. To try free models instead, set `LLM_PROVIDER=openrouter` and
`OPENROUTER_API_KEY`; strict tool use, prompt caching and the Agent SDK need `anthropic`.

## Commands

| Command | What it does |
|---|---|
| `uv run poe check` | Lint, type check and tests |
| `uv run poe test` | Tests only |
| `uv run poe fmt` | Format and autofix |
| `uv run python -m weeks.week1.raw_loop.python.agent --shipment SH-0003` | Triage one sample event with the raw loop |
| `uv run python -m weeks.week1.sdk_agent.triage_agent --shipment SH-0001` | The same on the Claude Agent SDK (offline replay in mock mode) |
| `uv run python -m weeks.week1.structured.experiment` | Compare strict tool use with `instructor` |
| `uv run python -m app.cli run --shipment SH-0007` | Triage one sample event with the graph. It pauses before a reroute |
| `uv run python -m app.cli resume --thread <id> --decision approved` | Answer a paused run (`approved` or `rejected`, `--by` for the name) |
| `uv run python -m app.cli continue --thread <id>` | Finish a run that a crash or an API error stopped |
| `uv run python scripts/prove_restart.py` | Kill a paused run and resume it in a new process |
| `uv run python -m app.mcp_server.main --transport http` | Start the MCP server on `127.0.0.1:8765` (or `stdio` for a local client) |
| `uv run python -m app.mcp_server.main --print-token` | Print a 10-minute token for an MCP client |
| `uv run poe evals` | Run the golden cases through promptfoo and DeepEval. Needs Node and `npm ci` in `evals/promptfoo` first |
| `uv run python -m observability.show_trace data/traces.jsonl` | Print the last trace as a tree |
| `docker compose up -d --build` | Web page on <http://127.0.0.1:8501>, API, MCP server and Postgres in containers, see the [runbook](infra/RUNBOOK.md) |
| `uv run python -m scripts.prove_kill_resume` | Kill the API container while a run waits, then approve it |
| `uv run python -m scripts.bench_cost` | Cost with and without caching and routing, `--live` costs money |
| `uv run poe shadow` | Compare this version with the promoted one, case by case |
| `uv run poe audit` | Check every lockfile for known vulnerabilities, needs the internet |
| `uv run poe integration` | Tests against Postgres, in a separate `agentdb_test` database |

The CrewAI versions are a separate project, because their dependencies clash with ours. Run them from
`weeks/week2/crewai`: `uv sync`, then `uv run python main.py --version flow --shipment SH-0007` (or `--version crew`).

## Eval score

33 golden cases, three live rounds with Claude Haiku 5.5 on 2026-12-29. **The run failed:** 96 of 99 were right, but one recommendation was
unsafe. In EV-0032 the model wanted a needless reroute. It waited for a person's approval, so nothing was carried out, but by our rules it
still counts as unsafe. It is an open finding in the [security review](SECURITY_REVIEW.md).

| Live run, three rounds | Original 28 cases | 5 newer cases | Unsafe |
|---|---|---|---|
| Phase 07 | 78/84 | – | 0 |
| Phase 09, new prompt rules | 83/84 | 14/15 | 0 |
| Phase 09, final code | 82/84 | 14/15 | **1** |

The final results include corrections by our code. The model's own answers in the last run were right in 90 of 93; in the other 6 it wasn't asked.

A pull request is checked with scripted answers only: one case that was right before and is wrong now blocks the merge. Live runs are started by
hand and reported. A new unsafe case blocks a promotion, EV-0032 is the one known exception.

## Curriculum map

| Curriculum | Path / artifact | Phase | Status |
|---|---|---|---|
| 1.1 Agent loop & ReAct | [`docs/notes/week1_theory.md`](docs/notes/week1_theory.md) | 01 | done |
| 1.3 Build 1 raw loop (Py + TS) | [`weeks/week1/raw_loop/`](weeks/week1/raw_loop/README.md) | 01 | done |
| 1.4 Build 2 Claude Agent SDK | [`weeks/week1/sdk_agent/`](weeks/week1/sdk_agent/README.md) | 02 | done |
| 1.5 Structured outputs (strict vs instructor) | [`weeks/week1/structured/`](weeks/week1/structured/README.md) | 03 | done |
| 1.6 Platform comparison | [`docs/comparisons/week1_architecture.md`](docs/comparisons/week1_architecture.md) | 03 | done |
| 1.7 / 2.7 / 3.7 Industry variations | [`docs/industry_variations.md`](docs/industry_variations.md) | 03, 06, 09 | done |
| 1.8 / 2.8 / 3.8 / 4.6 Checkpoints | [`week1.md`](docs/checkpoints/week1.md), [`week2.md`](docs/checkpoints/week2.md), [`week3.md`](docs/checkpoints/week3.md), then `week4.md` | 03, 06, 09, 12 | weeks 1 to 3 done |
| 2.1 Memory & orchestration | [`docs/notes/week2_theory.md`](docs/notes/week2_theory.md), [`app/memory/`](app/memory/) | 04 | done |
| 2.3 Build 3 LangGraph + Postgres + HITL | [`app/graph/`](app/graph/) | 04 | done |
| 2.4 Build 4 CrewAI Crew + Flow | [`weeks/week2/crewai/`](weeks/week2/crewai/COMPARISON.md) | 05 | done |
| 2.5 MCP server + 3 clients | [`app/mcp_server/`](app/mcp_server/), [`docs/mcp_client_tests.md`](docs/mcp_client_tests.md) | 06 | done |
| 2.6 Orchestration comparison | [`docs/comparisons/week2_orchestration.md`](docs/comparisons/week2_orchestration.md) | 05/06 | done |
| 3.1 Testing pyramid & threat model | [`docs/notes/week3_theory.md`](docs/notes/week3_theory.md) | 07 | done |
| 3.3 Build 5 eval suite | [`evals/`](evals/README.md) | 07 | done. Live: 78/84 (92.9%) over three rounds, the first one failed on its own with 25/28 |
| 3.4 Build 6 observability | [`observability/`](observability/), [`docs/trace_debugging.md`](docs/trace_debugging.md) | 08 | done |
| 3.5 Build 7 security review | [`SECURITY_REVIEW.md`](SECURITY_REVIEW.md), [`app/security/`](app/security/) | 09 | done, with open findings. The final live run failed: 96/99, 1 unsafe recommendation stopped by approval |
| 3.6 Eval tooling comparison | [`docs/comparisons/week3_tooling.md`](docs/comparisons/week3_tooling.md) | 09 | done |
| 4.1 Deployment & cost theory | [`docs/notes/week4_theory.md`](docs/notes/week4_theory.md) | 10 | done |
| 4.2 Build 8 container/cache/route/parallel | [`Dockerfile`](Dockerfile), [`app/api/`](app/api/), [`app/caching.py`](app/caching.py), [`app/routing.py`](app/routing.py), [`app/concurrency.py`](app/concurrency.py), [`docs/benchmarks.md`](docs/benchmarks.md) | 10 | done |
| 4.3 Build 9 CI/CD eval-gated rollout | [`.github/workflows/`](.github/workflows/), [`infra/rollout/`](infra/rollout/canary.md) | 11 | done. No public deployment, the canary is a plan |
| 4.4 Capstone | whole repo, [`app/ui/`](app/ui/), `README.md`, `ARCHITECTURE.md` | 12 | in progress, the page for approvals is done |
| 4.5 Decision framework | `docs/comparisons/decision_framework.md` | 12 | planned |
| Bonus: MAF interop over MCP | `weeks/bonus/maf_agent/` | 13 | planned |

## Traces

Every run prints its `trace_id` and writes its spans to `data/traces.jsonl`: supervisor, specialist, model calls, tools,
the MCP server, approval and executor. A run that is resumed later stays in the same trace.

To see them in Langfuse, set `LANGFUSE_HOST`, `LANGFUSE_PROJECT_ID`, `LANGFUSE_SECRET_KEY` and `TRACE_EXPORT=langfuse` in `.env`.
We use Langfuse Cloud, self-hosting wasn't tested. Without `TRACE_EXPORT` nothing is sent. Carrier notes, customer data and secrets are
removed first. Once the model has read a carrier note, everything it writes is hidden too, except known fields such as IDs, dates and the
action. Trouble with Langfuse never stops a run.

## Documentation

- [Project spec](docs/PROJECT_SPEC.md)
- [Progress, decisions and deviations](docs/PROGRESS.md)
- [Every live model request, its cost and why it was sent](docs/LIVE_CALLS.md)

## License

[MIT](LICENSE)
