# Current behaviour vs proposed improvement

Scope: the agent write path only. Everything below is synthetic; the "current behaviour" column
describes the committed v0.1 build in this repo, and where the live article's shipped facade differs
it says so explicitly.

| # | Area | Current behaviour (v0.1, demonstrated) | Proposed improvement (NOT built) | Status |
|---|---|---|---|---|
| 1 | Where the idempotency key lives | `idempotency_key` is a UNIQUE column on the write row; key and record live or die together | — | demonstrated |
| 2 | Replay semantics | Replay returns the committed receipt, and resumes dispatch if the record is not yet delivered | — | demonstrated |
| 3 | Separate "accepted" from "delivered" | Response carries `status: accepted` plus `delivery_state: delivered / pending_dispatch / dead_lettered` | A push/webhook callback so the caller does not have to poll `delivery_state` | proposal |
| 4 | Sink acknowledgement lost | Retried up to the budget; sink dedupes on outbox id; final state dead-letters rather than double-writes | Require vendors to expose a "have you got key X" endpoint and call it automatically before dead-lettering | proposal (needs a vendor contract) |
| 5 | Dead-letter recovery | Operator-triggered reconcile reads the sink first: if the ticket is there, settle with zero extra writes | Automatic reconcile on a schedule with an alerting threshold | proposal |
| 6 | Multiple sinks (partial acceptance) | Not supported — the sink is single. A second sink would reintroduce the burned-key problem | Per-sink outbox rows, each independently retried and reconciled | proposal, explicitly out of scope for this build |
| 7 | Invalid proposals | Refused before any state is written; rejection recorded in the audit table only | Per-caller rejection rate surfaced in a dashboard | proposal |
| 8 | Concurrent callers | Untested. `BEGIN IMMEDIATE` plus the UNIQUE constraint is the only guard | A load test with N parallel writers on the same key | proposal, and the article must say it is untested |
| 9 | Live article's shipped facade | Records the key before the sinks accept, so a sink failure burns the key; a same-key retry takes the replay path and does not publish | The v0.1 design in this repo: key on the record, commit-then-dispatch, replay resumes | difference between the two designs is the article's subject |

## Reading rule

Rows 1–3 and 7 are demonstrated by `evidence/ev-01/scenario_matrix.md` and
`tests/test_agent_write.py`. Row 4 is demonstrated only against the fake sink. Row 9 is a design
comparison, not a measurement — the live facade's behaviour is taken from its published source and
the article's own text, not from a run of it here.

Rows 5, 6 and 8 are proposals. None of them may appear in the draft as something that was built.
