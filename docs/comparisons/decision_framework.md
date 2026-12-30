# How to choose an agent framework

Curriculum 4.5. Five questions for the next framework, then our answers for four of them. Microsoft Agent Framework is **not measured**: we skipped
Phase 13, so its column comes from the documentation we read in [Week 1](week1_architecture.md#sources).

## The checklist

1. **State.** Does the work branch, loop or wait? If not, a thin SDK or a plain loop is enough.
2. **Control.** Can you write the route down as a rule? Then don't pay a model to find it.
3. **Durability.** Kill it yourself, don't trust the word "persisted". What happens if it dies after the yes? If two people say yes? If it dies halfway
   through the action?
4. **Maturity.** Look it up on the day: version, last release, breaking changes, who maintains it.
5. **Interop.** Can it use your tools over MCP without changes?

If a wrong action costs money, question 3 decides. If not, take the one with the least code.

## Our answers

| | LangGraph | CrewAI | Claude Agent SDK | Microsoft Agent Framework (not measured) |
|---|---|---|---|---|
| **1. State** | Graph with typed state | Flow: event steps. Crew: roles | A conversation | Agent or workflow graph |
| **2. Control** | Our code routes, 12/12 right by design | Flow the same. A Crew's manager was also right 12/12, for 1.8 times the cost | The model decides, hooks and permissions limit it | Depends on the mode |
| **3. Durability** | Passed all three questions, with our own lock and outbox | Flow survives a kill while it waits, but lost an action after a crash and ran one twice | Saves the conversation, not a workflow | Workflow checkpoints, not tested |
| **4. Maturity** (PyPI, 2026-12-30) | 1.3.6, 2026-12-22. No breaking changes until 2.0 | 1.15.56, 2026-12-27. 1.15.29 had breaking changes | 0.2.205, 2026-12-24. Marked alpha | 1.29.0, 2026-12-18. 1.0 since April 2026 |
| **5. Interop** | Runs on our MCP server | Speaks MCP. We used it with the shared Python tools | Speaks MCP. Claude Code, from the same maker, works with our server | Speaks MCP, not tested |
| **Cost per triage** | $0.00124 | Flow $0.00125, Crew $0.00226 | not comparable | – |
| **We'd take it for** | Approvals, money, several workers | Flow: fixed steps, one approver. Crew: prototypes | One agent with little code | Teams on Azure, after our own kill test |

Cost and routing are from [Week 2](week2_orchestration.md): five live runs per version, 12 for the route. Too few to compare the quality of the answers.

## For this project

Question 3 decided it. A reroute costs money and has to happen exactly once, after an approval that can take days. Only LangGraph passed, and not
without our own code around it.

**What we would keep if we changed the framework:** the tools behind MCP, the schemas, the safety rules, the 33 eval cases and the API. Only `app/graph`
would be rewritten, about 1,100 lines.
