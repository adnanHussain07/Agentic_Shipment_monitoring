| Lookups | At once | One by one | Side by side | Saved |
|---|---|---|---|---|
| Our tools over MCP | 2 | 20.8 ms | 30.9 ms | -49% |
| Our tools over MCP | 4 | 44.8 ms | 56.8 ms | -27% |
| Plus 200 ms per call | 2 | 431.2 ms | 228.5 ms | 47% |
| Plus 200 ms per call | 4 | 861.3 ms | 252.6 ms | 71% |

Median of 15 rounds. The 200 ms are made up, to show a slow carrier API.

In our live runs the model asked for more than one lookup in 4 of 373 replies with lookups.
