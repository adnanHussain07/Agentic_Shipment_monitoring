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
