# Architecture

Curriculum 4.4. The diagram is in the [README](README.md#architecture). This file says who does what, what is saved, and what happens when
something breaks.

## Parts

| Part | Job | Must never |
|---|---|---|
| [`app/ui`](app/ui/) | Shows runs, evals and costs, takes decisions | Talk to anything but the API |
| [`app/api`](app/api/) | Login, start and resume runs, triage waiting events | Take the approver's name from the request |
| [`app/graph`](app/graph/) | The run: check, specialist, approval, executor, close | Let a model choose the route or skip an approval |
| [`app/mcp_server`](app/mcp_server/) | The tools, and the way in for events | Start a run, or send without a token for that one message |
| [`packages/core`](packages/core/) | Schemas, prompts, safety rules, scripted model | Depend on a framework |

## One event, from start to end

1. An event comes in through the MCP server and is stored as waiting. The API's worker picks it up within seconds.
2. `pre_classify` looks for orders hidden in the note and for too many runs. If it finds something, a person gets the case and no model is asked.
3. The carrier in the event picks the specialist. This is a dictionary lookup, not a model call.
4. The specialist asks for the history and, where it matters, the customs calendar. Code compares each result with the request.
5. The answer has to fit `TriageResult`. If it dismisses the event, code checks that against deadline, temperature and calendar.
6. `human_approval` stops a reroute always, and a customer message if the model has read carrier text.
7. The executor runs the action, and the case is closed.

## State and memory

| Kind | Holds | Where | Lives |
|---|---|---|---|
| Context | What the specialist has seen | Message list in the process | One call |
| Memory | Earlier verdicts, fixed fields only, no text | Table `cases` | Until deleted. Only a hint |
| Durable state | Where the run stopped | LangGraph checkpoints in Postgres | Per run, across restarts |

The state itself is [`TriageState`](app/graph/state.py). Two fields only go one way: once a run is tainted or an injection is suspected, no later step
can take that back.

## Trust boundaries

- **Carrier text** (event and scan notes) is untrusted. It reaches the model only as marked data, and it taints the run.
- **The model** is untrusted too. It has read-only tools, and code checks its answers.
- **MCP callers** get scopes. A message needs a token for one run and one use, and the server reads the approval from the database itself.
- **People** sign in with a token. Only approvers can decide.
- **The database is trusted.** Whoever can write there can record an approval ([credentials](docs/credentials.md)).

## Durability

Every step is saved before the next one starts. A run's lock belongs to its database connection, so it goes away with the process. The outbox takes
one action per run, so a repeat does nothing. For events that were handed in, the run ID comes from the event, so a restart can't triage one twice.

[`verify_capstone.py`](scripts/verify_capstone.py) proves it on the containers: one run survives a kill, another one the deletion of the container.

## Routing and caching

- **Caching:** the prompt and tools of a specialist never change, so they are marked for the cache and loaded when the API starts. Measured: 39% less per
  triage.
- **Routing:** notes, unclear codes and earlier reviews go to the strong model, the rest to the fast one. A drafted reroute is asked again on the
  strong model. If the fast model is down, the strong one takes over, never the other way round.
- **Today both are Haiku**, so routing saves nothing yet. With Sonnet as the strong model it would save 35% (calculated).

## When something fails

| What | Then |
|---|---|
| Model is down | The run stops and can be continued. Waiting events stay waiting |
| An event fails three times for another reason | It is marked as failed, the events behind it go on |
| A tool is down | The model gets a clear error. The second failure of the same lookup sends the case to a person |
| Model gives an invalid or cut-off answer | A person gets the case |
| MCP server is down when a message should go out | The run stays open, nothing is lost |
| Process dies | The run goes on from its last saved step |
| Langfuse is down | One warning, runs go on |

## Why LangGraph

We built the task on a raw loop, the Agent SDK, LangGraph and CrewAI.

| Need | Raw loop | Agent SDK | CrewAI Flow | LangGraph |
|---|---|---|---|---|
| Wait days for a person | by hand | conversation only | yes | yes |
| Action runs once after a crash | by hand | – | no, it was lost | yes |
| Two approvals at once | by hand | – | action ran twice | second one refused |
| Lines of code | 155 | 308 | about 300 | 876 |

The columns aren't equal in scope: the first two are one agent without approval. LangGraph doesn't do all of this alone either. The lock, the outbox and
the check that a run really waits for a decision are our code. It gave us checkpoints we could build that on.

**What we would do differently:** for a tool with one approver and cheap actions, the CrewAI Flow would be enough.
Evidence: [week 1](docs/comparisons/week1_architecture.md), [week 2](docs/comparisons/week2_orchestration.md),
[decision framework](docs/comparisons/decision_framework.md).
