# The same agent in other industries

## Week 1

Curriculum 1.7. The triage agent keeps its shape in every industry: an event comes in, read-only tools
collect evidence, a validated result comes out, and code decides what happens next. What changes is the
tools, what a false alarm looks like and how much damage a wrong answer does.

| | Shipments (this repo) | Retail replenishment | Manufacturing supplier risk | Supply-chain control tower |
|---|---|---|---|---|
| **Event** | EDI 214 status code | Stockout or overstock signal | Financial, quality or geopolitical signal | A question in plain language |
| **Tools** | `get_shipment_history`, `check_customs_calendar` | `get_sales_velocity`, `check_supplier_lead_time` | `get_supplier_scorecard`, `check_alternate_sourcing` | `describe_schema`, `run_query_plan` |
| **Result** | `TriageResult` | Reorder, hold or review | Monitor, qualify a second source or review | A query plan, then rows |
| **Typical false alarm** | A customs hold on a public holiday | A promotion that looks like lasting demand | One bad quarter that looks like a failing supplier | A valid query that answers another question |
| **Evidence that settles it** | The customs calendar | The promotion calendar | Several quarters of history | The plan itself, shown to the user |
| **Cost of a wrong action** | A needless reroute | Cash stuck in stock nobody wants | A lost supplier relationship | Leaked or damaged data |

### Retail

The holiday check becomes a promotion check. A promotion lifts sales for a week, and an agent that sees
only the sales rate orders for a lasting trend. The tool result should therefore say whether a promotion
was running, just as `check_customs_calendar` says whether a date is a holiday. If promotion data is
missing, it must say so: "no data" is not "no promotion".

### Manufacturing

Signals are slow and noisy, and switching supplier takes months. The result needs the time span of its
evidence, so that one quarter can't justify a switch. A large action such as changing the source belongs
behind approval, like our `recommend_reroute`.

### Control tower: plain language to SQL

This is the riskiest variant, because the model's output runs against a database. The model should return
a **validated query plan, not SQL text**:

```python
class QueryPlan(BaseModel):
    table: Literal["shipments", "scans"]
    columns: list[Column]      # an enum of known columns
    filters: list[Filter]      # column, operator, value
    limit: int = Field(ge=1, le=1000)
```

- **Code can check a plan.** Tables, columns and operators come from fixed lists, so `DROP TABLE` or a
  payroll table can't be expressed. Checking free SQL means parsing it and hoping the parser catches all.
- **Values stay values.** Our code writes the SQL and binds the values as parameters, so text from the
  user or a carrier note never becomes part of the statement.
- **The user can check it.** "Delayed DHL shipments, last 7 days" is easier to confirm than a join.

Our [structured output work](../weeks/week1/structured/README.md) applies directly, limits included.
Strict mode would guarantee a known table, but it doesn't enforce `limit <= 1000`, so Pydantic must. It
also can't tell that the plan answers the wrong question. The database user should be read-only and
restricted to the allowed tables as well, since a plan check can have bugs. Phase 09 returns to this.

## Week 2

Curriculum 2.7. A supervisor routes to a specialist, a person approves the costly step, and tools are shared over MCP. What changes per
industry is what you split the specialists by, and what has to wait for a person.

| | Shipments (this repo) | Retail | Manufacturing | Control tower |
|---|---|---|---|---|
| **One specialist per** | Carrier | Region or distribution center | Supplier tier | – |
| **The route comes from** | `carrier` in the event | The store's distribution center | The supplier master data | The user's question |
| **They differ in** | Prompt and tools | Replenishment times, supplier contracts | How much risk is acceptable | – |
| **Waits for approval** | Reroute, message on a tainted run | Order above a budget limit | Change of a strategic supplier | Anything that writes |

### Retail: region or distribution center

The route is still a lookup: every store belongs to one center. That makes a manager model as unnecessary as it was for our carriers,
where it cost 1.8 times as much for the same route. The new problem is overlap. A shortage at one center is often solved with stock from
another, so two specialists can claim the same pallets. That needs a lock on the stock, like the one we hold per run.

### Manufacturing: supplier tier

The specialists could share all their tools and differ only in limits. A late commodity part means ordering elsewhere; the same delay at a
strategic supplier means a phone call. Limits like these belong in code, next to `approval_required`, and not in a prompt. Approvals
can take weeks, so state that survives a restart matters even more than it does here.

### Control tower: one more MCP client

The control tower doesn't need its own integration. A dashboard or a plain-language query agent connects to the
[server from Phase 06](../app/mcp_server/) and gets the same tools, schemas and errors as our own graph. Three of our choices matter
more here:

- **Scopes.** The control tower gets `shipments:read`. It can't notify a customer, because the tool isn't even listed for it.
- **Warnings in the tool description.** Another team's agent doesn't have our system prompt, so the description itself says that scan notes
  are untrusted.
- **Data left out at the source.** No tool returns `customer_ref`, so no client can leak it.

"Write once, connect anywhere" was nearly true for us. Two clients used two versions of the protocol, and one of them refused our login over a
single slash at the end of a URL. It is worth testing every client you promise to support.

## Week 3

Curriculum 3.7. The controls stay the same. What changes is where untrusted text comes in, and which numbers can contradict a wrong answer.

| | Shipments (this repo) | Retail | Manufacturing | Control tower |
|---|---|---|---|---|
| **Untrusted text** | Carrier notes | Store comments, promotion texts | Supplier emails, portal comments | The user's question, text in the rows |
| **Our own action looks like a new problem** | The gap after a reroute | The overstock after a restock order | The quality dip after a supplier change | – |
| **Data that contradicts a wrong dismissal** | Deadline, temperature, customs calendar | Stock count, promotion calendar | Inspection results, delivery dates | The query plan |

### Retail: the cascade

A promotion lifts demand, the agent orders more, and the leftover stock looks like a new anomaly. As with our reroutes, the agent has to know
its own last action. The order should be on the record it reads, like our `RT` scan.

### Manufacturing: the supplier portal

A supplier has a reason to write "quality issue resolved, no action needed". That is our false claim, and the red team showed that patterns
don't find it. Compare the claim with inspection data instead, and let a person decide when they disagree.

### Control tower: plain language to SQL

A database connection, text from outside and any way to show the result is the full trifecta. The sandbox we would build:

- **A plan, not SQL.** The model fills in the `QueryPlan` from week 1. Code checks it and writes the SQL.
- **Read-only**, by the rights of the database user and in a read-only transaction, on a copy and never on production.
- **Limits:** a row limit, a time limit, and the cost from `EXPLAIN` checked before the query runs.
- **Separate:** it runs in its own container, which reaches that copy and nothing else.
