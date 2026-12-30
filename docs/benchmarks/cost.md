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
