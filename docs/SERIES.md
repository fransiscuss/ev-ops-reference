# Series: what each article must demonstrate

Six articles, one every two weeks on fransiscuss.com. Each has a build week (code, tests, captured
evidence) and a draft week (the article, written from that evidence).

The rule that outranks the others: if a claim is not backed by a file in `evidence/`, it is either
weakened or labelled a proposal. Nothing is stated as experience that was not run.

| # | Article | Must demonstrate | Evidence artefacts |
|---|---------|------------------|--------------------|
| 1 | An Integration Architect Does Not Let the Agent Own the Write (update to existing post) | An agent-proposed write that commits once under retry, timeout and replay; a stated recovery path | failure-injection table, test output with exactly one committed record, timeout-recovery timeline |
| 2 | Matching AutoCharge to the Correct Connector | Simultaneous plug-ins, ambiguous events, a waiting window, and a refusal that is safe rather than a guess | state machine, synthetic case matrix, match/reject/false-match counts |
| 3 | Handling Duplicate and Out-of-Order EV Events | Dedupe by content, ordering inside a connector, correlation across connectors, replay that converges | scrambled-replay diff vs ordered baseline, dedupe decisions, boundary table |
| 4 | Building a Read-Only EV Diagnostics Assistant | A tool surface with no write verbs, retrieval over event history and docs, and stated blindness | demo transcript with real tool calls, scope table, limitations written before the demo |
| 5 | Evaluating AI Agents in Production (extension of existing post) | Unsupported answers, tool failures, access-boundary probes and escalation scored on a published dataset | JSONL dataset, harness, results table including failures |
| 6 | Taking an AI Assistant from Prototype to Operable Service | Requirements, deployment, observability, cost arithmetic, rollback executed once, evaluation gates, adoption measure | cost model with assumptions, rollback step log, trace examples |

## Out of scope, deliberately

- No production or employer system is described. The operator, sites, chargers and vehicles are invented.
- No protocol-compliance claim. OCPP message shapes are borrowed for realism; this is not a certified stack.
- No vendor endorsement, no benchmark league table, no invented adoption numbers.
