"""Downstream work-order sink with injectable faults.

Stands in for a ticketing/field-service system. It is idempotent on the outbox id it
receives, because that is the only contract we can enforce on a system we do not own:
"apply this key once, tell me if you have it".

Fault modes:
  ok                apply and acknowledge
  down              fail before applying (nothing written)
  apply_then_error  apply, then raise — the acknowledgement is lost, the effect is not
  slow              apply and acknowledge after a simulated delay (not used for crashes)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class SinkUnavailable(Exception):
    """Downstream rejected the call before applying it."""


class SinkAckLost(Exception):
    """Downstream applied the write but the acknowledgement did not come back."""


@dataclass
class FaultPlan:
    mode: str = "ok"
    # Number of calls that fail before the sink starts behaving. None = never recovers.
    fail_first: int | None = 0
    calls: int = field(default=0)

    def next_mode(self) -> str:
        self.calls += 1
        if self.fail_first is None or self.calls <= self.fail_first:
            return self.mode
        return "ok"


class SyntheticWorkOrderSink:
    def __init__(self, name: str = "ticketing-sink", fault: FaultPlan | None = None) -> None:
        self.name = name
        self.fault = fault or FaultPlan()
        self.tickets: dict[str, dict[str, Any]] = {}
        self.applied_calls: list[str] = []
        self.received_calls: list[str] = []

    def apply(self, outbox_id: str, ticket: dict[str, Any]) -> dict[str, Any]:
        self.received_calls.append(outbox_id)
        mode = self.fault.next_mode()
        if mode == "down":
            raise SinkUnavailable(f"{self.name}: connection refused")
        if outbox_id not in self.tickets:
            self.tickets[outbox_id] = {**ticket, "sink_id": f"{self.name}:{outbox_id}"}
            self.applied_calls.append(outbox_id)
        # Idempotent by outbox id: a re-delivery returns the existing ticket.
        if mode == "apply_then_error":
            raise SinkAckLost(f"{self.name}: applied {outbox_id} but response was lost")
        return self.tickets[outbox_id]

    def lookup(self, outbox_id: str) -> dict[str, Any] | None:
        """Reconciliation read: does the sink already hold this write?"""
        return self.tickets.get(outbox_id)

    @property
    def ticket_count(self) -> int:
        return len(self.tickets)
