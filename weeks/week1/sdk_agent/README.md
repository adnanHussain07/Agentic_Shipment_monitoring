# Build 2: the same agent on the Claude Agent SDK

Curriculum 1.4. The same task, prompt and two lookup tools as [Build 1](../raw_loop/README.md), but
the `claude-agent-sdk` package runs the loop.

## Run it

Mock mode is an **offline replay**. The SDK can't run against our mock client, so
[`replay.py`](replay.py) pushes the scripted tool calls through the real permission callback, tools
and log, then prints the scripted answer. The SDK itself is not running.

```
uv run python -m weeks.week1.sdk_agent.triage_agent --shipment SH-0001
```

For a live run, set `LLM_MODE=live`. The SDK starts the Claude Code CLI as a subprocess. The package
includes the CLI (about 150 MB), so there is nothing else to install.

| Setting | Meaning |
|---|---|
| `SDK_AUTH=subscription` | Default. Uses your own Claude login (`claude auth login`) and counts towards your plan's usage limits |
| `SDK_AUTH=api_key` | Uses `ANTHROPIC_API_KEY` and bills the API account |
| `SDK_MODEL` | Default `claude-haiku-5-5` |

- The run prints the auth method, never the key. It stops before the first model request if the CLI
  reports a different key source than the one you asked for.
- With `subscription`, the key and every variable that outranks the login are removed from the
  environment the CLI gets.
- `subscription` is for your own local runs. Anthropic doesn't allow offering a claude.ai login to
  other people in a product, so anything shared or in CI needs `api_key`.
- The SDK only works with `LLM_PROVIDER=anthropic`. Anything else stops with an error.

## Least privilege

| Layer | What it does |
|---|---|
| `tools=[]` | Removes every built-in tool: shell, files, web |
| `can_use_tool` | Allows our two lookup tools by name and denies the rest |
| Empty `allowed_tools` | An entry there is approved *before* the callback is asked |
| Session check | Stops the run if the CLI lists any tool besides our two |
| No local settings, skills or MCP servers | A developer's own setup can't add tools or instructions |
| `verbatim_prompts` | An `@path` inside a carrier note stays text and doesn't load a file |

Limits: 8 turns and $0.25 per run.

## Subagents

[`subagents.py`](subagents.py) (curriculum 3.6, item 2) has one main agent that can only start a carrier specialist, and three
specialists with their own tools. Without `LLM_MODE=live` it sends the same calls through the hook and the callback offline.

```
uv run python -m weeks.week1.sdk_agent.subagents
```

**The problem.** A subagent gets the permission mode of its parent. With `bypassPermissions` in the parent, every subagent has it
too and can't be given a stricter one. The issue the curriculum names
([claude-code #20264](https://github.com/anthropics/claude-code/issues/20264)) was closed as "not planned" on 2026-02-28
(checked 2026-12-28). A subagent without a `tools` list also sees every tool of the session.

| Layer | What it does |
|---|---|
| Parent in `default` mode | There is no loose mode to inherit |
| `tools` per subagent | It only sees its own tools |
| PreToolUse hook | Asked for every call. Refuses what isn't in the table for that agent |
| Permission callback | Looks up the same table again. A subagent it doesn't know gets nothing |

**Checked live on 2026-12-29** with `claude-agent-sdk` 0.2.194, one session, 4 requests. The subagent had no `tools` list on
purpose, so that it could try:

| Call | Hook | Callback |
|---|---|---|
| Main agent starts the specialist | allowed | **not asked** |
| Specialist: its own lookup | allowed | allowed |
| Specialist: customs calendar, not on its list | **refused** | not asked, the hook was first |
| Specialist: scorecard, the hook was told to skip it | skipped | **refused** |

- The SDK doesn't ask the callback before it starts a subagent. Which subagent may start is only checked by the hook.
- The callback gets the ID of a subagent but not its name. The name comes from the `SubagentStart` hook.
- The CLI lists the tool that starts a subagent as `Task` and calls it as `Agent`. A rule needs both names.
- Not tried live: a parent in `bypassPermissions` mode. We don't use it, and a test fails if someone sets it.

## The log

`data/week1_sdk_tool_calls.jsonl` gets one line per tool call (`ok`, `error` or `denied`) and one per
run with tokens and cost. Inputs and results are redacted. A call to a tool that isn't in the session
is refused by the CLI without asking the callback or the hooks, so those are logged from the message
stream instead.

The CLI also saves a full transcript under `~/.claude` by default. That one isn't redacted, so it is
switched off.

## Three things the SDK took over

| What | What the SDK does | Would we want more control? |
|---|---|---|
| **Context management** | Compacts the conversation when the window fills up. Build 1 resends everything and would fail in the end | Not for triage, a run is about three requests. For long runs yes: a summary could drop the one scan that matters |
| **Permissions and hooks** | Asks our callback before a tool runs and calls our hook after it. Build 1 has neither | Yes. The rules are easy to bypass by accident: an `allowed_tools` entry skips the callback, and refused calls never reach a hook. Phase 04 decides in our own code |
| **Running the tools** | Runs them in-process as MCP tools, checks the input and pairs each result with its call. Build 1 does this by hand and tests it | Mostly no, this is the part we were glad to lose. One catch: the SDK's input check runs first, so the model gets its error text and not our `ToolError` |

It also adds things we didn't ask for. Each request carries an extra identity line in the system
prompt, a message with the remaining token and dollar budget, and its own `max_tokens` (128,000).
Build 1 sends exactly what we wrote.

## What it did not give us

- **An explicit state graph.** The model picks the next step. "Always get approval before a reroute"
  can't be drawn as an edge.
- **Durable checkpoints.** Sessions can be saved and resumed, but there is no checkpoint after each
  step that another process could pick up in the middle of an approval.
- **Rich multi-agent tools.** Subagents are called like tools. There is no routing or shared state.

LangGraph covers these in Phase 04.

## Size

| Lines of code, without blanks, comments and docstrings | Build 1 | Build 2 |
|---|---|---|
| Whole file | 155 | 308 |
| `run_agent` only | 53 | 25 |

The loop shrank by half, but the file doubled. Build 2 does more: it logs tool inputs and results,
checks permissions, handles two kinds of login and locks the session down. A fair reading is that the
SDK saves the loop and costs configuration. The replay (60 lines) and tests are not counted.
Counted in Phase 02; an observer hook added in Phase 03 brings Build 1 to 159 and 56.

## Tests

[`test_sdk_agent.py`](../../../tests/unit/test_sdk_agent.py) runs offline and covers the callback, the
hook, the options, both auth methods and the replay. The end-to-end test in
[`tests/live`](../../../tests/live/test_sdk_agent_live.py) is marked `live`:

```
uv run pytest tests/live/test_sdk_agent_live.py -m live
```
