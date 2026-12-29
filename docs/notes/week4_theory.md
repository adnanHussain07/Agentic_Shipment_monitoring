# Week 4 theory: deployment, rollout and cost

Curriculum 4.1. The examples are from [Build 8](../benchmarks.md).

## The deployment follows the state

A tool call without memory fits a serverless function. Our triage doesn't: an approval can take days. There are two ways to deal with that: a
process that keeps running, or a process that may die at any time because everything it needs is stored elsewhere.

We do the second one, in a container. Runs, approvals, open events and logins are in Postgres. The container's own file system is read-only.
[`prove_kill_resume.py`](../../scripts/prove_kill_resume.py) kills it while a run waits, and a new one continues.

Two details matter more than they seem:

- **The ID of a run comes from its event.** After a restart the worker finds the same run again and continues it. A random ID would triage
  the event twice.
- **The lock belongs to the database connection.** If the process dies, so does the lock, and nobody has to clean up.

## CI/CD when the same input can give two answers

One green run proves little. EV-0032 was right in two of three live rounds, so a single round would have shown either 100% or an unsafe
result. That leads to two different gates:

- **A merge** needs the mock evals. They always give the same result, so a red one is a real regression in our code.
- **A promotion** needs scores over all cases, next to the scores of the version that runs now. A case that was right before and is wrong now
  counts, even if the total stays above 90%.

Shadow, canary and full rollout differ in who sees the new version: nobody, a few percent of the traffic, everyone.

## Four levers for cost and latency, in this order

1. **Caching.** No risk for the answers, the model sees the same text. Saves 39% here.
2. **Routing.** Saves more if the strong model is expensive, but a cheaper model can be wrong. It needs evals per model.
3. **Lookups side by side.** Only safe for tools that read. Saves nothing here: our tools are too fast, and the model rarely asks for two at once.
4. **Streaming.** Makes nothing faster. People see progress, but nothing happens before the checked result.
