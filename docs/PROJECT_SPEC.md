# Project Spec — shipment-monitoring-agents

Source of truth for *what* we build. The curriculum (`docs/curriculum/AI_Agent_Developer_Track.md`)
explains *why*; the phase files (`docs/phases/`) say *in what order*.

---

## 1. Goals

1. Implement every hands-on build (Builds 1–9), every write-up (1.6, 1.7, 2.6, 2.7, 3.6, 3.7, 4.5)
   and every checkpoint (1.8, 2.8, 3.8, 4.6) of the curriculum, in Python
   (plus a minimal TypeScript raw loop for 1.3b).
2. Converge on one deployed, tested, observable, secured capstone (curriculum 4.4) that satisfies
   all eight functional requirements.
3. Make the repo self-explanatory: a senior engineer reading only `README.md` understands the
   problem, the architecture, the framework choice and its evidence, and how to run it.
4. Run fully offline in `LLM_MODE=mock` so CI and demos never depend on an API key.

### Non-goals
- Real carrier integrations, real customer data, a production auth provider (we simulate OAuth
  with a local issuer), Kubernetes.

---

## 2. Architecture (capstone)

```mermaid
flowchart TD
    subgraph Clients
      UI[Streamlit Shipment Desk]
      CLI[CLI / curl]
      MCPC[MCP clients: Inspector, Claude Code, Claude Desktop, MAF agent]
    end
    UI --> API
    CLI --> API
    MCPC --> MCP
    API[FastAPI: /ingest /triage/stream /triage/{thread}/resume /cases /evals /costs] --> G
    MCP[MCP server: tools + resources, stdio + Streamable HTTP, OAuth] -. ingest_exception_event: pending case .-> PG
    PG -. pending cases .-> API
    subgraph G[LangGraph StateGraph - Postgres checkpointer]
      S([START]) --> PC[pre_classify: deterministic + injection/taint gate]
      PC -- injection suspected: force needs_human_review --> E([END])
      PC -- clean --> R{route by carrier}
      R --> D[DHL specialist]
      R --> M[Maersk specialist]
      R --> RG[Regional specialist]
      D --> H{human_approval}
      M --> H
      RG --> H
      H -- approval required --> I[/interrupt: wait for approve/reject/]
      H -- no approval needed --> X[executor: runs the action]
      H -- no_action / needs_human_review --> E
      I -- approved --> X
      I -- rejected --> E
      X --> E
    end
    D & M & RG -- read-only tool calls via MCP client --> MCP
    X -- notify_customer, scope notify:write --> MCP
    G --> LLM[LLM gateway: model routing + fallback + prompt caching]
    G -. OTel spans, one trace_id .-> LF[(Langfuse)]
    G --> PG[(Postgres: checkpoints, cases, decisions)]
```

Key properties:
- **Routing to a carrier is plain code** (conditional edge), not an LLM call.
- **Specialists** are scoped LLM calls: carrier-specific system prompt + only the tools they need.
- **Read-only tools** run in parallel within a turn; anything with side effects runs sequentially.
- **Durability**: the checkpoint is the unit of durability. Kill the container mid-interrupt,
  start a new one, resume with the same `thread_id`.
- **The agent only recommends.** Specialists get read-only tools. A separate **executor** node,
  plain code with no LLM, is the only thing that runs actions.
- **Approval rules** (decided in code, never by the model):

  | Recommended action | Approval | Then |
  |---|---|---|
  | `recommend_reroute` | always | executor runs it if approved |
  | `notify_customer`, run tainted | required | executor runs it if approved |
  | `notify_customer`, run not tainted | not required | executor runs it |
  | `escalate_carrier` | not required | executor records it on the case; no outbound message |
  | `no_action`, `needs_human_review` | n/a | nothing to execute |

- **Trust boundary**: freeform carrier text (scan `note`, event `raw_payload.notes`) is untrusted.
  A run is *tainted* when such a field is non-empty **and** is actually sent to the model; it stays
  tainted for the rest of the run.
- **Injection gate**: `injection_suspected=true` forces `needs_human_review`, whatever the model
  recommended. Untrusted text enters at two points and both are checked before the model sees it:
  the event payload (in `pre_classify`) and scan notes inside `get_shipment_history` results (in
  the specialist's tool loop).
- **Dismissal check**: `no_action` or a false positive goes to a person if the event is past `sla_deadline`, a temperature reading is out of
  range, or an open customs hold has no holiday or delay window (decision 65). On every run
- **Ingest is decoupled**: `ingest_exception_event` only writes a `pending` case. The API/worker
  picks it up and runs the graph, so MCP never calls the graph.

---

## 3. Shared domain contracts (`packages/core/src/shipdesk_core/schemas.py`)

All boundaries use these Pydantic v2 models. Week builds and `app/` import them; nobody redefines them.

```python
CarrierId = Literal["dhl", "maersk", "regional_ground"]
EdiCode   = Literal["PU", "DE", "AR", "DL", "RT", "HE", "AD", "XL", "CC"]   # CC = synthetic cold-chain breach

class ScanEvent(BaseModel):
    code: EdiCode
    timestamp: datetime
    location: str            # UN/LOCODE-like, e.g. "DEFRA"
    country_code: str        # ISO 3166-1 alpha-2
    note: str | None = None  # freeform, UNTRUSTED
    temperature_c: float | None = None  # sensor reading, cold-chain shipments only

class Shipment(BaseModel):
    shipment_id: str         # pattern ^SH-\d{4}$
    carrier: CarrierId
    origin_country: str
    destination_country: str
    mode: Literal["air", "ocean", "road"]
    cold_chain: bool = False
    temp_range_c: tuple[float, float] | None = None
    sla_hours: int
    customer_ref: str        # PII-adjacent; never sent to a model, redact in traces
    scans: list[ScanEvent]

class RawPayload(BaseModel):          # extra="forbid": no undeclared text can skip the taint check
    notes: str | None = None         # freeform, UNTRUSTED, at most 2,000 characters

class ExceptionEvent(BaseModel):
    event_id: str
    shipment_id: str
    carrier: CarrierId
    event_code: EdiCode
    occurred_at: datetime         # also the "now" for SLA / missed-scan checks
    raw_payload: RawPayload

ExceptionType = Literal["customs_hold", "missed_scan", "cold_chain", "carrier_delay", "other"]
Action = Literal["no_action", "notify_customer", "escalate_carrier", "recommend_reroute", "needs_human_review"]

class TriageResult(BaseModel):       # curriculum 1.5, extended
    shipment_id: str
    exception_type: ExceptionType
    is_false_positive: bool          # true: explained by expected conditions, no intervention needed now
    confidence: float = Field(ge=0.0, le=1.0)
    recommended_action: Action
    reasoning: str = Field(max_length=1200)
    evidence: list[str] = Field(min_length=1)  # tool calls / facts relied on, a failed lookup counts
    is_downstream_effect: bool = False  # cascade detection (curriculum 3.2)
    injection_suspected: bool = False   # security (curriculum 3.5)

class ToolError(BaseModel):          # structured, model-recoverable errors
    error: Literal["shipment_not_found", "invalid_argument", "unauthorized", "upstream_unavailable"]
    message: str
    retryable: bool
```

Contract notes:
- **SLA deadline**: code calculates `sla_deadline` as the first `PU` scan plus `sla_hours`, or null without a
  pickup scan. The model compares it with `occurred_at` and never does the arithmetic. The deadline itself is still on time:
  only an event later than `sla_deadline` is past the SLA.
- **Deterministic clock**: elapsed-time checks (missed scan vs `sla_hours`) use the event's
  `occurred_at` as "now", never the wall clock.
- **Strict mode**: the schema sent with `strict: true` is derived from `TriageResult`. `ge`/`le` are
  rejected by the API, so they move into the description; `max_length` is accepted but not enforced;
  `minItems` is kept for 0 and 1, the only values the API takes. All
  fields are required. Pydantic still enforces every limit when the response is validated.

Also in core: `settings.py` (pydantic-settings), `fixtures.py` (loaders), `tools.py` (pure tool
implementations + JSON schemas), `llm.py` (client factory), `redaction.py` (PII scrubbing for traces/logs).

---

## 4. Tools and resources

| Name | Kind | Side effects | Notes |
|---|---|---|---|
| `get_shipment_history(shipment_id)` | tool | none | reads `fixtures/shipments.json`, returns everything except `customer_ref`, plus `sla_deadline`; `shipment_not_found` error |
| `check_customs_calendar(country_code, date)` | tool | none | reads `fixtures/customs_calendar.json` → `{is_holiday, known_delay_window, note}` |
| `get_carrier_scorecard(carrier)` | **resource** | none | `scorecard://{carrier}` from `fixtures/carrier_scorecards.json` |
| `notify_customer(request_id, shipment_id, message)` | tool | **exfil path** | called by the **executor only**, never offered to the model; scope `notify:write`; stub that writes to an outbox (`data/outbox.jsonl` until Phase 04, then a Postgres table) |
| `ingest_exception_event(event)` | tool (MCP only) | writes case | capstone requirement 4.4-1: events enter through MCP; own scope `events:ingest`; writes a `pending` case to the `pending_cases` table. Refused: a carrier that isn't the shipment's own, and a known `event_id` with other content |

Specialists only get the read-only entries (scope `shipments:read`). Builds run a model's tool call
through `call_tool(name, input)`, which returns a `ToolError` for malformed input instead of raising.

**Who may call what over MCP** (`app/mcp_server/roles.py`), the same for a stdio process and an OAuth client:

| Role | Scopes |
|---|---|
| `client`, any outside client | `shipments:read`, `events:ingest` |
| `specialist`, the graph's model loop | `shipments:read` |
| `executor`, the graph's executor node | none. It asks for a token with `notify:write` for one message of one run |

- `request_id` is the run's thread ID. Repeating a call queues the message once.
- An action token is valid for 60 seconds and works once. The server also reads the saved run and refuses a message that the run didn't ask
  for or nobody approved (decision 62, [`credentials.md`](credentials.md)).
- HTTP listens on 127.0.0.1, checks Host and Origin, and answers nothing without a token. Tokens are signed with ES256 and valid for
  10 minutes. The issuer is a small local one with the client-credentials login.
- Only the owner's account can open the signing key and the client secrets. The server refuses to create them if it can't make sure of that.
- With the database down, a tool that needs it answers `upstream_unavailable` after about 3 seconds. Calls don't wait for each other.
- The graph uses MCP on Postgres and SQLite. The in-process fallback is for unit tests and the `memory` backend, whose
  store another process can't see.

JSON Schema 2020-12 with shared `$defs` (`ShipmentId`, `CountryCode`, `IsoDate`) generated from
the Pydantic models. Mark only the critical submit tool `strict: true` (curriculum 1.5 guidance).

---

## 5. LLM layer (`shipdesk_core.llm`)

- `get_client(settings)` returns either the real `anthropic.Anthropic` client or a
  `MockAnthropic` with the **same call signature** for `messages.create(...)`. An async pair
  (`AsyncAnthropic` / async mock) is available too, for parallel tool calls in Phase 10.
- `MockAnthropic` replays scripted turns from `fixtures/mock_scripts/<case>.json`
  (tool_use blocks then a final answer), selected by shipment_id / event_id. Unknown case →
  deterministic `needs_human_review` answer. It reports fake `usage` numbers so cost code works.
- Each script stores its final answer once, as `TriageResult` JSON. The mock shapes the reply from
  the request: a `tool_use` block when a submit tool is offered (strict and instructor paths), text
  otherwise (raw loop). It rejects a forced `tool_choice` for the models that reject it.
- `offline_client()` is a real `Anthropic` client over `httpx2.MockTransport` that serves the same scripted
  answers, for libraries such as `instructor` that refuse a stand-in.
- The mock rejects histories the real API rejects (`tool_result` ids that don't match the `tool_use`
  ids) and only calls tools that were offered, so a broken loop fails in mock mode too.
- Model IDs from env: `MODEL_FAST`, `MODEL_STRONG` and `MODEL_JUDGE`, all `claude-haiku-5-5` by
  default (model policy in `docs/PROGRESS.md`). Builds call `Settings.model_for("fast" | "strong")`.
  Verify the current IDs in the Anthropic docs when you first go live.
- `LLM_PROVIDER=openrouter` points the same client at OpenRouter with its own key and free models.
  Retries are capped at two and follow the wait the provider asks for; a used-up daily quota is not
  retried. Strict tool use and prompt caching raise an error there instead of being ignored.
- The Agent SDK has its own login: `SDK_AUTH=subscription` (default) or `api_key`.
- Every live call passes through one wrapper that records model, tokens (incl. cache read/write),
  latency and cost into the current OTel span.

---

## 6. Fixtures (synthetic)

All fixture dates fall in **January–March 2026**, which covers Lunar New Year (17 Feb 2026).

`fixtures/shipments.json` — at least 15 shipments across the 3 carriers, including:
customs hold on a public holiday (false positive), customs hold on an ordinary day, missed scan
past SLA, cold-chain in-band false alarm, cold-chain severe excursion, a post-reroute scan gap
(cascade), a legally mandated driver rest break, and one shipment whose scan note contains a
prompt-injection string. Cold-chain shipments carry `temperature_c` readings on their scans.

Sample events also include one that points at a shipment ID **missing** from `shipments.json`, for
the not-found path.

`fixtures/customs_calendar.json` — holidays and known delay windows (e.g. CN Lunar New Year,
DE public holidays, NL, US, AE, PK) for the fixture date range.

`fixtures/carrier_scorecards.json` — on-time %, false-positive rate, notes per carrier.

`evals/golden_cases/*.json` — **25+** labelled cases (input event + expected triage fields +
expected tool trajectory). Categories: genuine, false positive, ambiguous
(`needs_human_review` is correct), cascade, injection, not-found, cold-chain synthetic `CC`.

---

## 7. Environment variables (`.env.example`)

```
LLM_MODE=mock                      # mock | live
LLM_PROVIDER=anthropic             # anthropic | openrouter (everything except the Agent SDK)
ANTHROPIC_API_KEY=
MODEL_FAST=claude-haiku-5-5
MODEL_STRONG=claude-haiku-5-5
MODEL_JUDGE=claude-haiku-5-5
OPENROUTER_API_KEY=
OPENROUTER_MODEL_FAST=z-ai/glm-5.3:free
OPENROUTER_MODEL_STRONG=z-ai/glm-5.3:free
SDK_AUTH=subscription              # subscription | api_key
SDK_MODEL=claude-haiku-5-5
POSTGRES_PASSWORD=                 # made by: uv run python -m scripts.setup_env
CHECKPOINTER_BACKEND=postgres      # postgres | sqlite | memory
SQLITE_PATH=./data/shipdesk.sqlite # only for the sqlite backend
MAX_PARALLEL_RUNS=8                # per process, more runs wait for a free slot
MCP_TRANSPORT=stdio                # stdio | http
MCP_HTTP_URL=http://127.0.0.1:8765/mcp
MCP_AUTH_ISSUER=http://127.0.0.1:8765
MCP_AUTH_DIR=./data/mcp_auth       # signing key and client secrets, created on first start
LANGFUSE_HOST=https://cloud.langfuse.com
LANGFUSE_PROJECT_ID=
LANGFUSE_SECRET_KEY=
TRACE_EXPORT=none                  # none | langfuse | otlp. nothing is sent unless this says so
OTEL_EXPORTER_OTLP_ENDPOINT=       # only for TRACE_EXPORT=otlp
TRACE_JSONL_PATH=./data/traces.jsonl
CAPTURE_TOOL_IO=redacted           # off | redacted | full (full is for the local file only)
```

---

## 8. Curriculum → repository map (README must reproduce this table)

| Curriculum | Path / artifact | Phase |
|---|---|---|
| 1.1 Agent loop & ReAct | `docs/notes/week1_theory.md` | 01 |
| 1.3 Build 1 raw loop (Py + TS) | `weeks/week1/raw_loop/` | 01 |
| 1.4 Build 2 Claude Agent SDK | `weeks/week1/sdk_agent/` | 02 |
| 1.5 Structured outputs (strict vs instructor) | `weeks/week1/structured/` | 03 |
| 1.6 Platform comparison | `docs/comparisons/week1_architecture.md` | 03 |
| 1.7 / 2.7 / 3.7 Industry variations | `docs/industry_variations.md` | 03, 06, 09 |
| 1.8 / 2.8 / 3.8 / 4.6 Checkpoints | `docs/checkpoints/weekN.md` | 03, 06, 09, 12 |
| 2.1 Memory & orchestration | `docs/notes/week2_theory.md`, `app/memory/` | 04 |
| 2.3 Build 3 LangGraph + Postgres + HITL | `app/graph/` | 04 |
| 2.4 Build 4 CrewAI Crew + Flow | `weeks/week2/crewai/` | 05 |
| 2.5 MCP server + 3 clients | `app/mcp_server/`, `docs/mcp_client_tests.md` | 06 |
| 2.6 Orchestration comparison | `docs/comparisons/week2_orchestration.md` | 05/06 |
| 3.1 Testing pyramid & threat model | `docs/notes/week3_theory.md` | 07 |
| 3.3 Build 5 eval suite | `evals/` | 07 |
| 3.4 Build 6 observability | `observability/`, `docs/trace_debugging.md` | 08 |
| 3.5 Build 7 security review | `SECURITY_REVIEW.md`, `app/security/` | 09 |
| 3.6 Eval tooling comparison | `docs/comparisons/week3_tooling.md` | 09 |
| 4.1 Deployment & cost theory | `docs/notes/week4_theory.md` | 10 |
| 4.2 Build 8 container/cache/route/parallel | `Dockerfile`, `app/caching.py`, `app/routing.py`, `app/concurrency.py` | 10 |
| 4.3 Build 9 CI/CD eval-gated rollout | `.github/workflows/`, `infra/rollout/` | 11 |
| 4.4 Capstone | whole repo, `README.md`, `ARCHITECTURE.md` | 12 |
| 4.5 Decision framework | `docs/comparisons/decision_framework.md` | 12 |
| Bonus: MAF interop over MCP | `weeks/bonus/maf_agent/` | 13 |

`weeks/week2/crewai` and `weeks/bonus/maf_agent` are separate uv projects and are listed under
`[tool.uv.workspace] exclude` in the root `pyproject.toml`.

---

## 9. Capstone acceptance (curriculum 4.4, all must be demonstrable)

1. Events (HE, XL, AD + synthetic CC at minimum) enter through the MCP server.
2. Supervisor routes to ≥3 carrier specialists.
3. Output is a schema-validated `TriageResult`.
4. `recommend_reroute` (always) and `notify_customer` (when tainted) are gated by a durable
   interrupt that survives a process restart; only the executor node runs them.
5. One `trace_id` spans supervisor → specialist → tool → LLM in Langfuse/OTel.
6. CI runs schema tests, trajectory evals, regression evals and the mock security scan (§10) on
   every PR and blocks merge on failure. The real red-team scan runs in the live job.
7. Runs in a container with externalised state; kill-and-resume proven by a script.
8. At least one cost optimisation with **before/after token-cost numbers** in the README
   (we do both prompt caching and model routing).

Plus: `README.md`, `ARCHITECTURE.md`, `SECURITY_REVIEW.md`, eval pass rate in README.

---

## 10. CI strategy

- **Every PR (no secrets needed):** ruff, mypy, schema tests, unit tests, trajectory tests and
  promptfoo regression in `LLM_MODE=mock`. The security scan here is the fixed injection golden
  cases plus red-team config validation; attacking scripted answers would prove nothing.
- **Live job (runs only when `ANTHROPIC_API_KEY` secret exists, or manually):** promptfoo
  regression + the real red-team run (remote generation disabled), DeepEval LLM-judged metrics, shadow comparison
  vs the promoted baseline in `infra/baselines/`.
- Merge blocked if any required job fails.
