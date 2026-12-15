# Raw agent loop in TypeScript

The same loop as the [Python version](../README.md), on `@anthropic-ai/sdk`. Needs Node 20 or newer.

```
cd weeks/week1/raw_loop/ts
npm ci
npx tsx agent.ts --shipment SH-0003
```

It runs in mock mode unless `LLM_MODE` is `live`, and replays the scripts in
`fixtures/mock_scripts`. `--max-turns 1` shows the human-review result, and `npm run types` runs the
type check. This folder is not part of CI.

For a live run, set `LLM_MODE` to `live` and `ANTHROPIC_API_KEY` in your shell. Unlike the Python
version, this one does not read `.env`. Live runs cost money. `LLM_PROVIDER=openrouter` works here too,
with `OPENROUTER_API_KEY`.

| File | What is in it |
|---|---|
| `agent.ts` | The loop and the command line |
| `tools.ts` | The two lookups, reading the shared fixtures |
| `mock.ts` | Scripted model replies for offline runs |

`tools.ts` repeats the two lookups from `shipdesk_core`, because TypeScript can't import the Python
package. If the Python ones change, change these too.

## Compared with Python

- The loop is the same: same stop reasons, same content blocks, same rule for tool results.
- TypeScript narrows content blocks on `type`; Python uses `isinstance`.
- Python validates tool input with Pydantic. Here the checks are written by hand, since types are
  gone at run time.
- There is no turn log and there are no unit tests here.
