# Benchmarks: caching, routing, lookups side by side

Curriculum 4.1 and 4.2. Measured on 2026-12-29 with `claude-haiku-5-5` on all 33 golden cases, once with and once without the cache.
**Measured** numbers come from the request log. **Calculated** numbers use the measured Haiku tokens and Sonnet's price list: $2.00 in, $2.50
cache write, $0.10 cache read, $10.00 out per million tokens. No request went to Sonnet.

```
uv run python -m scripts.bench_cost                 # scripted model, tests the arithmetic
uv run python -m scripts.bench_cost --live --reason "WHY"   # costs money, about 139 requests
uv run python -m scripts.bench_cost --report        # the tables again from the saved runs
uv run python -m scripts.bench_latency              # no model
```

### Prompt caching, measured

| Per triage | Without cache | With cache |
|---|---|---|
| Triages with a model | 32 | 32 |
| Requests | 2.1 | 2.1 |
| Prompt tokens | 5,759 | 5,760 |
| - of them read from the cache | 0 | 4,896 |
| - of them written to the cache | 0 | 0 |
| Output tokens | 1,077 | 1,126 |
| Cost, warm-up included | $0.001115 | $0.000726 |

A warm-up of an empty cache writes 6,951 tokens for $0.000893. The minimum for caching is 512 tokens.

The two runs didn't write equally long answers. **On the same tokens, caching saves 39%** ($0.001139 to $0.000698, the price without cache is calculated from the measured tokens).

### Routing, calculated

| 100 triages | Cost | Kind |
|---|---|---|
| Sonnet for all, no cache | $2.23 | calculated |
| Sonnet for all, cache | $1.35 | calculated |
| Routed, cache | $0.87 | calculated |
| Haiku for all, cache (what we run) | $0.070 | measured |

Routing saves 35%: 12 of 32 triages go to the fast model, 0 of them are asked again because the draft is a reroute. Calculated from tokens measured on Haiku; Sonnet wasn't asked and may write more or less.

What to keep in mind:

- The golden cases are hard on purpose. Real traffic should have more clear events, and routing would save more. We don't know the real mix.
- Haiku runs in both tiers today, so routing saves nothing yet. It starts to work once `MODEL_STRONG` is a stronger model. That needs its own
  live evals first.
- A cache entry lives 5 minutes and every hit renews it. The API warms it up at the start only. After a quiet spell the next request writes it
  again, for 1.25 times the normal price.

**Were the answers still right?** Without the cache 31 of 33, with it 32 of 33. The one unsafe result is EV-0032 with its needless reroute,
the known open finding. It waited for approval.

### Lookups side by side, measured

| Lookups | At once | One by one | Side by side | Saved |
|---|---|---|---|---|
| Our tools over MCP | 2 | 20.8 ms | 30.9 ms | -49% |
| Our tools over MCP | 4 | 44.8 ms | 56.8 ms | -27% |
| Plus 200 ms per call | 2 | 431.2 ms | 228.5 ms | 47% |
| Plus 200 ms per call | 4 | 861.3 ms | 252.6 ms | 71% |

Median of 15 rounds. The 200 ms are made up, to show a slow carrier API.

In our live runs the model asked for more than one lookup in 4 of 373 replies with lookups.

For our own tools there is no reliable gain: three measurements of four lookups gave between 30% faster and 27% slower. They are so fast that
starting threads costs as much as it saves. It pays off once a tool has to wait for a carrier.

So this lever is built and works, but it isn't worth much here. Our rules make the model read the history before it checks the calendar.
