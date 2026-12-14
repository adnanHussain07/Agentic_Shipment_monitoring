# Phase 08 — Week 3, Build 6: observability

**Curriculum:** 3.4 · **Spec:** §2, §7

## Goal
One `trace_id` from supervisor → specialist → tool → LLM call, following the OpenTelemetry
GenAI semantic conventions, exported to Langfuse, so a multi-hop failure can be debugged **from
the trace alone**.

## Before coding
Check the current status/names of the GenAI semantic-convention attributes (agent and tool spans
were experimental mid-2026) and Langfuse's OTLP ingestion endpoint + auth header format.

## Tasks
1. `observability/otel_config.py` — TracerProvider + BatchSpanProcessor; exporters chosen by env:
   OTLP → Langfuse (Cloud free tier by default; optional self-host compose profile documented),
   plus always a JSONL span exporter to `TRACE_JSONL_PATH` for offline use and tests.
2. `observability/instrumentation.py`
   - `agent_span(name, agent_id, version)` → `gen_ai.agent.*` attributes; wrap supervisor and each
     carrier node.
   - `tool_span(tool_name, args)` → span name `execute_tool`, `gen_ai.tool.name`,
     `gen_ai.tool.call.arguments/result` captured per `CAPTURE_TOOL_IO` (off|redacted|full)
     using `shipdesk_core.redaction`.
   - LLM-call span from the single LLM wrapper: `gen_ai.request.model`,
     `gen_ai.usage.input_tokens/output_tokens`, cache read/write tokens, `gen_ai.response.finish_reasons`.
   - Propagate context across the MCP boundary (trace headers on HTTP transport) so MCP server
     spans join the same trace.
3. `trace_id` stored in `TriageState` and returned by the CLI/API.
4. **Bug-injection exercise** — `observability/inject_bug_demo.py`: env flag makes
   `regional_agent` call `check_customs_calendar` with the wrong country code. Run it, then write
   `docs/trace_debugging.md`: the root cause found **using only the trace** (span tree, attributes
   you relied on). If you needed the source code, add the missing attributes and redo.
5. Tests: with the JSONL exporter, assert one trace contains supervisor, specialist, tool and LLM
   spans sharing a `trace_id`, and that redaction removed `customer_ref`.

## Acceptance
```
uv run poe check
uv run python observability/inject_bug_demo.py   # prints trace_id; trace visible in Langfuse if configured
```

## Update
`docs/PROGRESS.md` row 3.4, phase 08.

## Commit
`feat(week3): otel genai spans with propagated trace ids, langfuse export, trace-only debugging`
