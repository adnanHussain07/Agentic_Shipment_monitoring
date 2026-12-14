# Phase 02 — Week 1, Build 2: same agent on the Claude Agent SDK

**Curriculum:** 1.4 · **Spec:** §4

## Goal
Rebuild the identical triage agent on `claude-agent-sdk` (Python) and record, concretely,
what the SDK abstracts away versus the raw loop.

## Before coding
- Install `claude-agent-sdk` in a dependency group or a sub-project under `weeks/week1/sdk_agent/`.
- **Verify the real API** (installed source/docs). The curriculum's `AgentDefinition(...)` snippet
  is explicitly approximate. Expect concepts like: options object, in-process MCP tools created
  from decorated Python functions, a `can_use_tool` permission callback, and Pre/PostToolUse hooks.
  Check whether the SDK requires the Claude Code CLI binary to be present and document it.

## Tasks
1. `weeks/week1/sdk_agent/triage_agent.py`
   - Register `get_shipment_history` and `check_customs_calendar` as **in-process MCP tools**
     wrapping `shipdesk_core.tools` (no duplicated logic).
   - System prompt in `weeks/week1/sdk_agent/system_prompt.md` (shared wording with Build 1).
   - **Least privilege:** a permission callback that allows only those two tools and denies
     everything else (file edits, shell, web). Prove it with a test that asks for a disallowed tool.
   - **Hook:** log every tool call + result to `data/week1_sdk_tool_calls.jsonl` (redacted).
   - Explicit turn budget.
2. Mock strategy: the SDK talks to a real model, so add a thin adapter so unit tests can exercise
   the permission callback and hook functions directly without a live session. Mark the
   end-to-end test `@pytest.mark.live`.
3. `weeks/week1/sdk_agent/README.md` — must contain the curriculum's required note:
   **three things the SDK abstracted away** (e.g. context compaction, permission modes/hooks,
   in-process MCP execution) and for each, whether you'd want more control. Also list what it did
   **not** give you (explicit state graph, durable checkpoints, rich multi-agent primitives).
4. Measure and record LOC of Build 1 vs Build 2 (excluding tests) in PROGRESS "Measured numbers".

## Acceptance
```
uv run poe check                      # unit tests for callback + hook pass in mock mode
(live) run the SDK agent on SH-0001   # succeeds; JSONL log written
```

## Update
`docs/PROGRESS.md` row 1.4, phase 02, Deviations (SDK API differences).

## Commit
`feat(week1): claude agent sdk triage agent with permission callback and logging hook`
