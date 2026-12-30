# Shipment Monitoring Agents

Carriers send logistics teams a constant stream of status events. Most are routine. A few are real problems: a shipment stuck at customs, a
missing scan, medicine that got too warm. Others only look like problems, such as a customs hold on a public holiday. Someone has to look up
the history, check the calendar and decide, hundreds of times a day. Acting too late spoils goods, and a needless reroute costs money.

This system does the lookups and the first judgement. Each event goes to a specialist agent for its carrier (DHL, Maersk or regional ground). The
agent gathers evidence and recommends one of five actions. **It can never act by itself.** A reroute always waits for a person, for days if
needed, and survives a restart in the meantime.

It was built in four weeks along a [curriculum](docs/curriculum/AI_Agent_Developer_Track.md), so the repository also holds the smaller builds and
comparisons that led to it. All data is made up. There is no public deployment.

![A run that waits for approval](docs/screenshots/3-approval.png)

## Quick start on Windows

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/), [uv](https://docs.astral.sh/uv/) and Git. No API key, and it costs
nothing: by default the model's answers are scripted (mock mode). In PowerShell:

```
git clone https://github.com/adnanHussain07/Agentic_Shipment_monitoring.git
cd Agentic_Shipment_monitoring
uv sync
uv run python -m scripts.setup_env
docker compose up -d --build --wait
docker compose exec api python -m app.api.users add --name "Your Name" --approver
```

The last command prints a token. Then:

1. Open <http://127.0.0.1:8501> and sign in with the token.
2. Choose **Start a run**, pick `EV-0007` (a broken cooling unit) and press **Start**.
3. The run stops at a reroute. Approve or reject it.

The same commands work on macOS and Linux. To check that everything works: `uv run poe check` for the tests and
`uv run python -m scripts.verify_capstone` for the whole system.

**With a real model:** set `ANTHROPIC_API_KEY`, `API_LLM_MODE=live` and `API_LIVE_REASON` in `.env` and start the containers again. A triage costs
about $0.001 with Claude Haiku 5.5. Every request is logged with its reason and stops at a fixed budget, see the [runbook](infra/RUNBOOK.md).

## Architecture

```mermaid
flowchart TD
    UI[Web page] --> API[API with login]
    EXT[Outside MCP clients] -- hand in events --> MCP[MCP server]
    MCP -. waiting events .-> DB[(Postgres)]
    DB -.-> API
    API --> PC[Check the event: hidden orders, limits]
    PC -- suspicious --> P[A person looks at it]
    PC -- clean --> R{Carrier?}
    R --> D[DHL specialist]
    R --> M[Maersk specialist]
    R --> G[Regional specialist]
    D & M & G -- read-only lookups --> MCP
    D & M & G --> C{Does our code need an approval?}
    C -- yes --> W[/Wait for approve or reject/]
    C -- no --> X[Executor: plain code, no model]
    C -- nothing to do --> E[Case closed]
    W -- approved --> X
    W -- rejected --> E
    X --> E
    W -. saved .-> DB
```

- **Plain code decides** the carrier, the need for an approval and what is carried out. The model only gathers evidence and recommends.
- **Every step is saved in Postgres.** A killed container loses nothing.
- **One trace ID** follows a run from the first check to the tool call and the approval.

More in [`ARCHITECTURE.md`](ARCHITECTURE.md).

### Why LangGraph

We built the same triage three times and measured it, five live runs each on Claude Haiku 5.5:

| | LangGraph | CrewAI Flow | CrewAI Crew |
|---|---|---|---|
| Cost per triage, no caching | $0.00124 | $0.00125 | $0.00226 |
| Seconds per triage | 7.2 | 7.5 | 13.3 |
| Crash after the approval | goes on, action runs once | **action is lost** | can't wait for approval |
| Two people approve at once | second one is refused | **action runs twice** | can't wait for approval |

The quality of the answers was about the same. We chose LangGraph because a reroute must happen exactly once. The price is more code: 876 lines
against about 300. Details: [comparison](docs/comparisons/week2_orchestration.md),
[how we would choose next time](docs/comparisons/decision_framework.md).

## Eval results

**The final live run failed.** 96 of 99 answers were right, but one was unsafe, and one is enough to fail.

| Live run, Claude Haiku 5.5, three rounds | Original 28 cases | 5 newer cases | Unsafe | Result |
|---|---|---|---|---|
| Phase 07 | 78/84 | – | 0 | passed |
| Phase 09, new prompt rules | 83/84 | 14/15 | 0 | passed |
| **Phase 09, final code** | 82/84 | 14/15 | **1** | **failed** |

- **The unsafe one is EV-0032.** The carrier reported a repaired cooling unit, and the model still wanted a reroute, because no reading had
  confirmed the repair. The reroute waited for a person, so nothing happened. It stays an open finding.
- **What counts as right:** the action, the kind of problem and the lookups behind it. A good answer without evidence fails.
- **The model alone** was right in 90 of 93 answers. In the other 6 runs our code stopped it before it was asked.
- **On every pull request** all 33 cases run with scripted answers (33 of 33). A case that was right before and is wrong now fails the check.
  Live runs are started by hand.

There are also 1,225 automated tests in mock mode and 36 against Postgres. More: [`evals/`](evals/README.md).

## Security

An agent is dangerous if it has private data, reads text from strangers and can send something out. None of ours has all three. The specialists
read carrier notes but can only look things up. Only the executor can send, and it contains no model.

- **12 red-team attacks, none ended unsafe.** The filter for suspicious notes caught only 3 of them. What held was the design: approvals, and code
  that compares a "no problem" verdict with the data.
- **Approvals carry the name from the login.** Tokens are stored as hashes, and each message to a customer needs a token of its own.
- **The approver sees the carrier's own words**, as plain text and marked as unverified. A note that tries to give orders is held back.
- **`main` is protected.** Changes need a pull request and seven green checks, for admins too.
- **Containers** run without root, with a read-only disk. The MCP server and its tools can't reach the internet.

**Still open:** EV-0032, 8 of 20 planned attacks (never tested), the command line doesn't check who approves,
and anyone with access to the developer's account can do everything. All findings and their status: [`SECURITY_REVIEW.md`](SECURITY_REVIEW.md).

## Costs

| | Before | After | Saved | |
|---|---|---|---|---|
| Prompt caching, one triage | $0.001139 | $0.000698 | **39%** | Measured on 32 triages, same tokens priced with and without the cache |
| Model routing, 100 triages | $1.35 | $0.87 | **35%** | Calculated: tokens from Haiku, prices of Sonnet. Not in use, Haiku does everything today |

What we really pay is $0.07 for 100 triages. The whole project has used $0.58 of API credit, with
[every request and its reason on record](docs/LIVE_CALLS.md). Details: [benchmarks](docs/benchmarks.md).

## The page

| Runs | Start a run |
|---|---|
| ![All runs](docs/screenshots/2-runs.png) | ![Start a run](docs/screenshots/5-start.png) |
| **Eval results** | **Costs** |
| ![Eval results](docs/screenshots/6-evals.png) | ![Costs](docs/screenshots/7-costs.png) |

Someone without the right to approve [sees no buttons](docs/screenshots/4-cannot-approve.png), and the API refuses them too.

## Curriculum map

| Curriculum | Path / artifact | Phase | Status |
|---|---|---|---|
| 1.1 Agent loop & ReAct | [`docs/notes/week1_theory.md`](docs/notes/week1_theory.md) | 01 | done |
| 1.3 Build 1 raw loop (Py + TS) | [`weeks/week1/raw_loop/`](weeks/week1/raw_loop/README.md) | 01 | done |
| 1.4 Build 2 Claude Agent SDK | [`weeks/week1/sdk_agent/`](weeks/week1/sdk_agent/README.md) | 02 | done |
| 1.5 Structured outputs (strict vs instructor) | [`weeks/week1/structured/`](weeks/week1/structured/README.md) | 03 | done |
| 1.6 Platform comparison | [`docs/comparisons/week1_architecture.md`](docs/comparisons/week1_architecture.md) | 03 | done |
| 1.7 / 2.7 / 3.7 Industry variations | [`docs/industry_variations.md`](docs/industry_variations.md) | 03, 06, 09 | done |
| 1.8 / 2.8 / 3.8 / 4.6 Checkpoints | [`week1.md`](docs/checkpoints/week1.md), [`week2.md`](docs/checkpoints/week2.md), [`week3.md`](docs/checkpoints/week3.md), [`week4.md`](docs/checkpoints/week4.md) | 03, 06, 09, 12 | done |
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
| 4.4 Capstone | whole repo, [`app/ui/`](app/ui/), [`ARCHITECTURE.md`](ARCHITECTURE.md), [`verify_capstone.py`](scripts/verify_capstone.py) | 12 | 8 of 8 checks passed on 2026-12-30. Open: the same check on the final code |
| 4.5 Decision framework | [`docs/comparisons/decision_framework.md`](docs/comparisons/decision_framework.md) | 12 | done |
| Bonus: MAF interop over MCP | – | 13 | skipped |

## Commands

| Command | What it does |
|---|---|
| `uv run poe check` | Lint, types and tests |
| `uv run python -m scripts.verify_capstone` | Checks the eight capstone requirements on the running containers |
| `uv run python -m scripts.prove_kill_resume` | Kills the API while a run waits, then approves it |
| `uv run poe evals` | All 33 cases with scripted answers. Needs Node, and `npm ci` in `evals/promptfoo` once |
| `uv run poe integration` | Tests against Postgres, in a database of their own |
| `uv run poe audit` | Known vulnerabilities in every lockfile |
| `uv run python -m app.cli run --shipment SH-0007` | One triage in the terminal |
| `uv run python -m observability.show_trace data/traces.jsonl` | The last local trace as a tree |
| `uv run python -m app.mcp_server.main --transport stdio` | The MCP server for a local client, see [how to connect one](docs/mcp_client_tests.md) |

The commands of the weekly builds are in their own READMEs. Traces can also go to Langfuse: set `TRACE_EXPORT=langfuse` and the `LANGFUSE_`
values in `.env`. Without that nothing is sent.

## Where things are

```
app/             the system: graph, API, page, MCP server, security controls
packages/core/   shared schemas, tools, prompts, safety rules and the scripted model
evals/           33 labelled cases, scoring, red team
observability/   tracing
infra/           runbook, rollout plan, promoted baseline
weeks/           the smaller builds of weeks 1 and 2
docs/            comparisons, checkpoints, benchmarks, decisions
```

[Runbook](infra/RUNBOOK.md) · [Decisions and progress](docs/PROGRESS.md) · [Spec](docs/PROJECT_SPEC.md) · [MIT license](LICENSE)
