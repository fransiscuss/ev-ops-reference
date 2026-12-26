# Event model

The series uses one event envelope and one session state machine throughout. Keeping these stable is
what lets article 3 (duplicates and ordering) and article 4 (read-only diagnostics) talk about the
same data without translating.

## Envelope

| Field | Type | Why it is there |
|-------|------|-----------------|
| `event_id` | string | Producer-assigned identity of this delivery. A re-delivery gets a **new** `event_id`. |
| `dedupe_key` | string | Stable content identity: `sha1(charger_id, connector_id, type, seq)`. Two deliveries of the same fact share it. |
| `occurred_at` | ISO-8601 UTC | When the charger says it happened. Used for ordering. |
| `ingested_at` | ISO-8601 UTC | When we received it. Used to prove out-of-order arrival. |
| `seq` | int | Per (charger, connector) monotonic counter from the device. The only ordering signal a charger gives us. |
| `site_id`, `charger_id`, `connector_id` | string, string, int | Scope. Ordering is only meaningful inside a connector. |
| `transaction_id` | int or null | Session correlation. Null before a transaction starts. |
| `type` | enum | `StatusNotification`, `Authorize`, `TransactionStarted`, `MeterValues`, `TransactionEnded`. |
| `id_token` | object or null | `{type: ISO14443 \| ISO14443, value: <uid>}` for card/wallet auth. |
| `ev_mac` | string or null | Vehicle identity used by automatic (AutoCharge) sessions. Synthetic, stable per vehicle. |
| `payload` | object | Type-specific body: meter registers, status, error code. |

`dedupe_key` deliberately excludes `occurred_at`, `ingested_at` and `event_id`: a re-sent event with a
fresh timestamp is still the same fact, and that is exactly the case that produces double-counted
energy in production.

## Session state machine

```
idle ──StatusNotification(Occupied)──▶ plugged
plugged ──Authorize(id_token|ev_mac)──▶ identified
identified ──TransactionStarted──▶ active
active ──MeterValues──▶ active
active ──TransactionEnded──▶ closed
plugged|identified ──timeout(waiting window)──▶ rejected
identified ──two connectors claim one vehicle inside the window──▶ ambiguous
ambiguous ──resolve──▶ matched | rejected
```

Why `ambiguous` is a state and not an error: with automatic identification, one vehicle MAC can be
seen on two connectors inside the same waiting window (a second plug-in, a retry, a cable swap).
Forcing a match there is how you bill the wrong session, so the design has an explicit place to wait
and an explicit way to refuse.

## Ordering boundaries

- **Guaranteed (per connector):** `seq` increases; `TransactionEnded` for a transaction arrives after
  its `TransactionStarted` in the device's own numbering.
- **Not guaranteed:** arrival order across connectors; arrival order across chargers; that a
  `MeterValues` batch arrives before `TransactionEnded`; that `Authorize` precedes
  `TransactionStarted` (it routinely does not after a reconnect).
- **Never assumed:** global order from `ingested_at`. It is a local receipt clock and two chargers
  can hand over in any order.

Article 3 exists because these three lines are the whole problem: dedupe by content, order by `seq`
inside a connector, correlate by `transaction_id` across everything else.

## What this model does not cover

- OCPP 1.6 and 2.0.1 differ in message names and in how transactions are opened (StartTransaction vs
  TransactionEvent). The envelope is deliberately transport-shaped, with one adapter per protocol.
- Reservations, smart-charging profiles, firmware and diagnostics messages are out of scope.
- No claim of specification compliance. Message shapes are borrowed for realism.
