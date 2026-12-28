# Timeout after commit — recovery timeline

Ticket `WO-5DE53982`. Virtual clock, base 2026-03-02T08:00:00.000Z. Synthetic: no real system was called.

| at (UTC) | actor | action | detail |
|---|---|---|---|
| 2026-03-02T08:00:00.000Z | facade | committed | key=prop-1f88d3c05ae2 fp=f12e6545f793a4e7 |
| 2026-03-02T08:00:00.004Z | dispatcher | delivered | attempt=1 outbox=OUT-WO-5DE53982 |
| 2026-03-02T08:00:00.004Z | network | response_lost | status=accepted delivery_state=delivered |
| 2026-03-02T08:00:12.004Z | facade | replay | key=prop-1f88d3c05ae2 state=delivered |

The gap between `response_lost` and `replay` is the caller's 12-second backoff.
There is no second `delivered` row because the sink was not called twice.
