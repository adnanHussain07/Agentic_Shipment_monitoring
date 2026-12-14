# Week 1 theory: the agent loop and ReAct

Curriculum 1.1. The examples are from our own [raw loop](../../weeks/week1/raw_loop/README.md).

## The loop

An agent is a loop around a model call. You send a prompt and a list of tools. The model either
answers or asks for a tool. If it asks, you run the tool, add the result to the conversation and call
the model again. It ends when the model answers.

The model never runs anything. It only writes a request, and our code decides whether and how to run
it. That gap is where validation, permissions and approval belong.

## ReAct

ReAct (Yao et al., 2022) mixes reasoning with actions. Instead of planning everything first and
acting once, the model reasons a little, acts, looks at the result and then decides on the next step.

Shipment SH-0003 shows why that helps:

1. The event only says "held at customs", so the agent fetches the shipment history.
2. The history shows a hold in the US since Sunday 8 March. Only now does it know which country and
   dates to check, so it asks for the customs calendar.
3. The calendar shows no holiday, so the hold is a real problem and not a false alarm.

Step 2 could not have been planned from the event alone.

## Three questions for every framework

| Question | Raw loop | Other answers |
|---|---|---|
| How is state kept between turns? | A flat list of messages in memory | A typed state object (LangGraph), roles and tasks (CrewAI Crew) |
| Who decides what happens next? | The model, until it answers or the turn budget runs out | Our code through explicit edges (LangGraph, CrewAI Flows), or a supervisor agent |
| What survives a crash? | Nothing; the run starts again from the event | Checkpoints in Postgres (LangGraph), stored sessions (Claude Agent SDK) |

## What this means for the capstone

- Losing state is fine for a run of a few seconds. It isn't when a reroute waits hours for approval,
  so the capstone needs checkpoints.
- Letting the model pick the next lookup is useful. Letting it pick who approves a reroute is not, so
  routing and approval stay in code.
- Every loop needs a budget and a clear result for when it runs out. Ours is `needs_human_review`.
