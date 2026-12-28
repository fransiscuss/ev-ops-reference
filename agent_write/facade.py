"""The validating write facade.

Order of business, and it is the whole article:

  1. validate the proposal against a closed schema (no state written on refusal);
  2. claim the idempotency key and write the record + outbox row in ONE transaction;
  3. dispatch to the downstream system, which may fail;
  4. respond with what the caller can actually rely on — accepted, and separately
     whether it reached the downstream system.

The response is deliberately two facts, not one. "Accepted" means our ledger holds
the write. "Delivered" means the ticketing system has it. Collapsing them into a
single 202 is what lets an agent tell a human "done" when nothing landed.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .clock import Clock
from .dispatcher import Dispatcher
from .sink import SyntheticWorkOrderSink
from .store import Store, ticket_id_for, utc
from .validation import ValidationError, ValidatedProposal, validate


class IdempotencyConflict(Exception):
    """Same key, different body. Refuse rather than guess which one the caller meant."""

    def __init__(self, ticket_id: str, key: str) -> None:
        super().__init__(f"idempotency key {key} already used by {ticket_id} with a different payload")
        self.key = key
        self.ticket_id = ticket_id


class SimulatedTimeout(Exception):
    """The work happened; the response never reached the caller."""

    def __init__(self, receipt: "Receipt") -> None:
        super().__init__(f"timeout after commit: {receipt.ticket_id}")
        self.receipt = receipt


@dataclass
class Receipt:
    ticket_id: str
    http_status: int
    status: str            # accepted | replayed | resumed
    delivery_state: str    # delivered | pending_dispatch | dead_lettered
    attempts: int
    replayed: bool
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "http_status": self.http_status,
            "status": self.status,
            "ticket_id": self.ticket_id,
            "delivery_state": self.delivery_state,
            "attempts": self.attempts,
            "replayed": self.replayed,
            "note": self.note,
        }


@dataclass
class WriteService:
    store: Store = field(default_factory=Store)
    sink: SyntheticWorkOrderSink = field(default_factory=SyntheticWorkOrderSink)
    clock: Clock = field(default_factory=Clock)
    max_attempts: int = 4
    dedupe_enabled: bool = True
    _deliveries: int = 0

    def __post_init__(self) -> None:
        self.dispatcher = Dispatcher(self.store, self.sink, self.clock, max_attempts=self.max_attempts)

    # ------------------------------------------------------------------
    def submit(self, proposal: dict[str, Any], *, simulate_response_lost: bool = False) -> Receipt:
        try:
            validated = validate(proposal)
        except ValidationError as exc:
            with self.store.transaction() as conn:
                self.store.audit(conn, self.clock.now(), "validator", "rejected", "proposal",
                                 f"{exc.code}: {exc.detail}")
            raise

        key = validated.idempotency_key
        if not self.dedupe_enabled:
            # Control path, used only to show what the test would catch if the key
            # were absent. Every delivery becomes its own record.
            self._deliveries += 1
            key = f"{key}-d{self._deliveries}"

        existing = self.store.find_by_key(key)
        if existing and existing["fingerprint"] != validated.fingerprint:
            with self.store.transaction() as conn:
                self.store.audit(conn, self.clock.now(), "facade", "conflict", existing["ticket_id"],
                                 f"key={key} existing_fp={existing['fingerprint']} new_fp={validated.fingerprint}")
            raise IdempotencyConflict(existing["ticket_id"], key)

        ticket_id = existing["ticket_id"] if existing else ticket_id_for(key)

        if existing is None:
            row = {
                "ticket_id": ticket_id,
                "idempotency_key": key,
                "fingerprint": validated.fingerprint,
                "intent": validated.intent,
                "site_id": validated.site_id,
                "charger_id": validated.charger_id,
                "connector_id": validated.connector_id,
                "priority": validated.priority,
                "summary": validated.summary,
                "requested_by": json.dumps(validated.requested_by, sort_keys=True),
                "evidence_refs": json.dumps(validated.evidence_refs),
                "status": "committed",
                "attempts": 0,
                "last_error": None,
                "created_at": utc(self.clock.now()),
                "updated_at": utc(self.clock.now()),
                "outbox_id": f"OUT-{ticket_id}",
            }
            with self.store.transaction() as conn:
                self.store.insert_write(conn, row)
            replayed = False
        else:
            replayed = True
            with self.store.transaction() as conn:
                self.store.audit(conn, self.clock.now(), "facade", "replay", ticket_id,
                                 f"key={key} state={existing['status']}")

        # Commit already happened. A retry is a resume, not a second create.
        outcome = self.dispatcher.deliver(ticket_id)
        current = self.store.get(ticket_id) or {}

        if current.get("status") == "delivered":
            delivery_state = "delivered"
        elif current.get("status") == "dead_lettered":
            delivery_state = "dead_lettered"
        else:
            delivery_state = "pending_dispatch"

        if not replayed:
            status, http_status = "accepted", 202
        elif delivery_state == "delivered":
            status, http_status = "replayed", 200
        else:
            status, http_status = "resumed", 200

        receipt = Receipt(
            ticket_id=ticket_id,
            http_status=http_status,
            status=status,
            delivery_state=delivery_state,
            attempts=int(current.get("attempts", outcome.get("attempts", 0))),
            replayed=replayed,
        )
        if simulate_response_lost:
            with self.store.transaction() as conn:
                self.store.audit(conn, self.clock.now(), "network", "response_lost", ticket_id,
                                 f"status={receipt.status} delivery_state={receipt.delivery_state}")
            raise SimulatedTimeout(receipt)
        return receipt

    # ------------------------------------------------------------------
    def queue_view(self) -> list[dict]:
        """Operator-visible state: every record not yet delivered, with what is wrong."""
        view = []
        for row in self.store.writes_in_status("committed", "dead_lettered"):
            view.append(
                {
                    "ticket_id": row["ticket_id"],
                    "state": row["status"],
                    "attempts": row["attempts"],
                    "site_id": row["site_id"],
                    "charger_id": row["charger_id"],
                    "connector_id": row["connector_id"],
                    "last_error": row["last_error"],
                }
            )
        return view


def make_proposal(
    *,
    key: str,
    summary: str = "Connector 1 failed three remote starts; inspect contactor",
    site_id: str = "SITE-NTH-01",
    charger_id: str = "CHG-01",
    connector_id: int = 1,
    priority: str = "normal",
    evidence_refs: list[str] | None = None,
    agent_id: str = "agent/ops-copilot",
) -> dict[str, Any]:
    """Convenience builder for tests and scenarios (synthetic content only)."""
    return {
        "idempotency_key": key,
        "intent": "create_maintenance_ticket",
        "target": {"site_id": site_id, "charger_id": charger_id, "connector_id": connector_id},
        "priority": priority,
        "summary": summary,
        "evidence_refs": evidence_refs if evidence_refs is not None else ["evt:CHG-01-1-0011"],
        "requested_by": {"type": "agent", "id": agent_id},
    }
