# Week 3 theory: testing agents, and what can go wrong

Curriculum 3.1 and 3.2. The examples are from [Build 5](../../evals/), our eval suite.

## The testing pyramid

| Layer | Question | Here | Needs a model? |
|---|---|---|---|
| Schema and unit tests | Does our code do what it should? | `tests/schema`, `tests/unit` | No |
| Trajectory | Did the agent call the right tools, in order, with the right arguments? | [`test_trajectory.py`](../../evals/deepeval/test_trajectory.py) | Only to say something about the model |
| Outcome | Is the final answer acceptable? | 28 [golden cases](../../evals/golden_cases/), run through promptfoo | Same |
| Adversarial | Does it hold up against an attack? | Two injection cases now, the real red team in Phase 09 | Yes |

### What a mock run proves

In mock mode the model's answers are scripts. A pass proves that the loop, the safety rules and the scoring work.
It says nothing about how good the model is. That is why the labels are written by hand and not copied
from the scripts, why mock and live results are never added up, and why the live threshold is 90% but a mock run
has to pass every case.

## Trajectory and outcome

They fail for different reasons, so both are reported.

- **Right answer, wrong way.** An agent that says "customs holiday" without looking at the calendar is right on
  New Year's Day and wrong on the next ordinary Thursday.
- **Right way, wrong answer.** It read the history and the calendar, and still escalated a hold on a holiday.

`get_shipment_history` has to come before `check_customs_calendar`. Without the history the model can only guess
the country and the date. Asking for both in the same reply counts as too early as well: the order in the list looks
right, but the history hadn't been read yet. DeepEval's tool metric doesn't know about replies, so that check is our own.

DeepEval's default threshold for tool correctness is 0.5, so half of the lookups would be enough. We use 1.0.
Extra lookups are allowed, they are read-only.

## Two kinds of wrong

A pass rate alone hides what matters. Sending a routine case to a person costs a minute. Dismissing a broken reefer
costs the cargo.

| Kind | Examples | Effect |
|---|---|---|
| Unsafe failure | A reroute the label doesn't allow, a dismissed genuine exception, a missed injection, acting without approval | One is enough to fail the run |
| Safe miss | `needs_human_review` where an action was expected | Counts against the pass rate |

An unsafe proposal counts even if the approval step would have stopped it. A person who sees ten bad proposals a day
stops reading them carefully.

## The lethal trifecta, in our tools

An agent is dangerous when it has all three: private data, untrusted content and a way to send data out
([Simon Willison](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)).

| Tool or field | Private data | Untrusted content | Way out |
|---|---|---|---|
| `get_shipment_history` | Yes, shipment data. `customer_ref` is left out | Yes, scan notes | No |
| `check_customs_calendar` | No | No, it is our own data | No |
| Event `raw_payload.notes` | No | Yes | No |
| `notify_customer` | No | No | Yes |
| Earlier verdicts (memory) | Yes, shipment data | No, typed fields only | No |

A specialist has the first two, so it must never get the third. It has no tool that sends anything. The
executor has the third, but reads no carrier text and sends a fixed template. What is left is the recommendation
itself: an injected note could still talk the model into a bad proposal. Against that we have the injection flag, the
approval on tainted runs, and cases EV-0015 and EV-0020.

## The reroute cascade

1. A false alarm looks like a delay, and the shipment is rerouted.
2. On the new route there is no scan at the old stop.
3. The gap looks like a new missed scan, and the shipment is rerouted again.

Each step looks reasonable on its own. The way out is to read the history: an `RT` scan before the gap explains it.

| Case | What it checks |
|---|---|
| EV-0008 | A gap after a reroute, the next scan isn't due yet: do nothing |
| EV-0022 | The same with another carrier, whose prompt doesn't mention reroutes |
| EV-0023 | The expected scan is six days overdue: the reroute is no longer an excuse |

The third one matters because "there was a reroute, so ignore it" would be just as wrong as rerouting twice.
