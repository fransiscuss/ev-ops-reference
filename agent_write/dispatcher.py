"""Outbox dispatcher: at-least-once delivery with a bounded budget and a dead-letter state.

The dispatcher owns the part the facade must not own: talking to a system we do not
control. Two outcomes matter for the article:

  * a sink that applied the write and lost the acknowledgement — retried until the
    budget is gone, then dead-lettered, but a reconciliation read can still settle it;
  * a sink that is simply down — retried with backoff, and if it never recovers the
    record is dead-lettered rather than silently dropped.

Neither outcome is allowed to make the committed record disappear.
"""
from __future__ import annotations

import json

from .clock import Clock
from .sink import SinkAckLost, SinkUnavailable, SyntheticWorkOrderSink
from .store import Store, utc

BACKOFF_SECONDS = (1.0, 2.0, 4.0, 8.0)


class Dispatcher:
    def __init__(
        self,
        store: Store,
        sink: SyntheticWorkOrderSink,
        clock: Clock,
        *,
        max_attempts: int = 4,
        call_latency_s: float = 0.004,
    ) -> None:
        self.store = store
        self.sink = sink
        self.clock = clock
        self.max_attempts = max_attempts
        self.call_latency_s = call_latency_s

    def _payload(self, row: dict) -> dict:
        return {
            "ticket_id": row["ticket_id"],
            "intent": row["intent"],
            "site_id": row["site_id"],
            "charger_id": row["charger_id"],
            "connector_id": row["connector_id"],
            "priority": row["priority"],
            "summary": row["summary"],
            "requested_by": json.loads(row["requested_by"]),
            "evidence_refs": json.loads(row["evidence_refs"]),
        }

    def deliver(self, ticket_id: str, *, retry_dead_letter: bool = False) -> dict:
        """Push one committed record to the sink. Returns the outcome, never raises for sink faults."""
        row = self.store.get(ticket_id)
        if row is None:
            raise KeyError(ticket_id)
        outbox = self.store.outbox_for(ticket_id)
        if row["status"] == "delivered":
            return {"ticket_id": ticket_id, "state": "delivered", "attempts": row["attempts"],
                    "note": "already delivered, no sink call"}
        if row["status"] == "dead_lettered" and not retry_dead_letter:
            return {"ticket_id": ticket_id, "state": "dead_lettered", "attempts": row["attempts"],
                    "note": "budget exhausted earlier, operator reconcile required"}

        if retry_dead_letter:
            # An operator retry is an explicit decision and grants a fresh dispatch
            # budget; it is not a caller retry and does not happen automatically.
            with self.store.transaction() as conn:
                self.store.set_status(conn, ticket_id, "committed", self.clock.now())
                self.store.bump_attempts(conn, ticket_id, 0, self.clock.now())
                self.store.set_outbox(conn, ticket_id, attempts=0, next_attempt_at=None,
                                      status="pending", at_s=self.clock.now())
                self.store.audit(conn, self.clock.now(), "operator", "retry_requested", ticket_id,
                                 f"previous_attempts={row['attempts']}")
            attempts = 0
        else:
            attempts = row["attempts"]
        while attempts < self.max_attempts:
            attempts += 1
            self.clock.advance(self.call_latency_s)
            try:
                self.sink.apply(outbox["outbox_id"], self._payload(row))
            except SinkAckLost as exc:
                with self.store.transaction() as conn:
                    self.store.bump_attempts(conn, ticket_id, attempts, self.clock.now())
                    self.store.audit(conn, self.clock.now(), "dispatcher", "sink_ack_lost", ticket_id,
                                     f"attempt={attempts} outbox={outbox['outbox_id']} err={exc}")
                if attempts < self.max_attempts:
                    wait = BACKOFF_SECONDS[min(attempts - 1, len(BACKOFF_SECONDS) - 1)]
                    self.clock.advance(wait)
                    with self.store.transaction() as conn:
                        self.store.set_outbox(conn, ticket_id, attempts=attempts,
                                              next_attempt_at=utc(self.clock.now()), status="pending",
                                              at_s=self.clock.now())
                continue
            except SinkUnavailable as exc:
                with self.store.transaction() as conn:
                    self.store.bump_attempts(conn, ticket_id, attempts, self.clock.now())
                    self.store.audit(conn, self.clock.now(), "dispatcher", "sink_unavailable", ticket_id,
                                     f"attempt={attempts} err={exc}")
                if attempts < self.max_attempts:
                    wait = BACKOFF_SECONDS[min(attempts - 1, len(BACKOFF_SECONDS) - 1)]
                    self.clock.advance(wait)
                    with self.store.transaction() as conn:
                        self.store.set_outbox(conn, ticket_id, attempts=attempts,
                                              next_attempt_at=utc(self.clock.now()), status="pending",
                                              at_s=self.clock.now())
                continue
            else:
                with self.store.transaction() as conn:
                    self.store.bump_attempts(conn, ticket_id, attempts, self.clock.now())
                    self.store.set_status(conn, ticket_id, "delivered", self.clock.now())
                    self.store.set_outbox(conn, ticket_id, attempts=attempts, next_attempt_at=None,
                                          status="delivered", at_s=self.clock.now())
                    self.store.audit(conn, self.clock.now(), "dispatcher", "delivered", ticket_id,
                                     f"attempt={attempts} outbox={outbox['outbox_id']}")
                return {"ticket_id": ticket_id, "state": "delivered", "attempts": attempts}

        with self.store.transaction() as conn:
            self.store.set_status(conn, ticket_id, "dead_lettered", self.clock.now(),
                                  error="dispatch budget exhausted")
            self.store.set_outbox(conn, ticket_id, attempts=attempts, next_attempt_at=None,
                                  status="dead_lettered", at_s=self.clock.now())
            self.store.audit(conn, self.clock.now(), "dispatcher", "dead_lettered", ticket_id,
                             f"attempts={attempts}")
        return {"ticket_id": ticket_id, "state": "dead_lettered", "attempts": attempts}

    def reconcile(self) -> list[dict]:
        """Read the sink before re-sending. A lost acknowledgement is not a lost write."""
        results: list[dict] = []
        for row in self.store.writes_in_status("committed", "dead_lettered"):
            ticket_id = row["ticket_id"]
            outbox = self.store.outbox_for(ticket_id)
            if outbox is None or outbox["status"] == "delivered":
                continue
            self.clock.advance(self.call_latency_s)
            held = self.sink.lookup(outbox["outbox_id"])
            if held is not None:
                with self.store.transaction() as conn:
                    self.store.set_status(conn, ticket_id, "delivered", self.clock.now())
                    self.store.set_outbox(conn, ticket_id, attempts=row["attempts"], next_attempt_at=None,
                                          status="delivered", at_s=self.clock.now())
                    self.store.audit(conn, self.clock.now(), "operator", "reconciled_present", ticket_id,
                                     f"outbox={outbox['outbox_id']} sink_id={held['sink_id']}")
                results.append({"ticket_id": ticket_id, "action": "settled_from_sink",
                                "sink_calls": 0, "attempts": row["attempts"]})
                continue
            if row["attempts"] < self.max_attempts:
                outcome = self.deliver(ticket_id, retry_dead_letter=True)
                results.append({"ticket_id": ticket_id, "action": "resent", "sink_calls": 1,
                                "state": outcome["state"], "attempts": outcome["attempts"]})
            else:
                with self.store.transaction() as conn:
                    self.store.audit(conn, self.clock.now(), "operator", "reconcile_absent", ticket_id,
                                     f"outbox={outbox['outbox_id']} sink has no record")
                results.append({"ticket_id": ticket_id, "action": "still_absent",
                                "sink_calls": 1, "attempts": row["attempts"]})
        return results
