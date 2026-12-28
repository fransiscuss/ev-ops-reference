#!/usr/bin/env python3
"""Tests for the agent-write path.

Every test names the failure it is defending against. The interesting ones are the
duplicate, the lost acknowledgement and the permanently dead sink — a test suite that
only checks the happy path is how the twin-order bug ships.

Runs without pytest:  python3 tests/test_agent_write.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_write import (  # noqa: E402
    FaultPlan,
    IdempotencyConflict,
    SimulatedTimeout,
    SyntheticWorkOrderSink,
    ValidationError,
    WriteService,
    make_proposal,
)

KEY = "proposal-7f3c9a51b2"


def svc(*, mode: str = "ok", fail_first: int | None = 0, max_attempts: int = 4, dedupe: bool = True) -> WriteService:
    return WriteService(
        sink=SyntheticWorkOrderSink(fault=FaultPlan(mode=mode, fail_first=fail_first)),
        max_attempts=max_attempts,
        dedupe_enabled=dedupe,
    )


def test_duplicate_delivery_commits_once() -> None:
    s = svc()
    receipts = [s.submit(make_proposal(key=KEY)) for _ in range(3)]
    assert s.store.count_by_key(KEY) == 1, "three deliveries of one proposal must produce one record"
    assert s.store.total_outbox() == 1
    assert s.sink.ticket_count == 1
    assert [r.replayed for r in receipts] == [False, True, True]
    assert len(s.sink.received_calls) == 1, "a replay must not call the sink again"


def test_without_dedupe_every_delivery_creates_a_record() -> None:
    """Control: proves the duplicate test above can actually fail."""
    s = svc(dedupe=False)
    for _ in range(3):
        s.submit(make_proposal(key=KEY))
    assert s.store.total_writes() == 3
    assert s.sink.ticket_count == 3


def test_timeout_after_commit_replays_same_ticket() -> None:
    s = svc()
    try:
        s.submit(make_proposal(key=KEY), simulate_response_lost=True)
    except SimulatedTimeout as exc:
        first = exc.receipt
    else:
        raise AssertionError("expected the simulated transport failure")
    assert first.status == "accepted"

    retry = s.submit(make_proposal(key=KEY))
    assert retry.ticket_id == first.ticket_id
    assert retry.replayed is True
    assert retry.delivery_state == "delivered"
    assert s.store.count_by_key(KEY) == 1
    assert s.sink.ticket_count == 1


def test_ack_lost_retries_without_double_write() -> None:
    s = svc(mode="apply_then_error", fail_first=1)
    receipt = s.submit(make_proposal(key=KEY))
    assert receipt.delivery_state == "delivered"
    assert receipt.attempts == 2
    assert len(s.sink.received_calls) == 2, "sink was called twice"
    assert len(s.sink.applied_calls) == 1, "sink applied the write once (idempotent on outbox id)"
    assert s.sink.ticket_count == 1


def test_sink_down_then_recovered() -> None:
    s = svc(mode="down", fail_first=3, max_attempts=5)
    receipt = s.submit(make_proposal(key=KEY))
    assert receipt.delivery_state == "delivered"
    assert receipt.attempts == 4
    assert s.sink.ticket_count == 1


def test_dead_letter_then_reconcile_settles_from_sink() -> None:
    s = svc(mode="apply_then_error", fail_first=None, max_attempts=3)
    receipt = s.submit(make_proposal(key=KEY))
    assert receipt.delivery_state == "dead_lettered"
    assert s.sink.ticket_count == 1, "sink holds the write even though our ack was lost"

    results = s.dispatcher.reconcile()
    assert results == [{"ticket_id": receipt.ticket_id, "action": "settled_from_sink",
                        "sink_calls": 0, "attempts": 3}]
    row = s.store.get(receipt.ticket_id)
    assert row["status"] == "delivered"
    assert s.sink.ticket_count == 1


def test_sink_down_forever_dead_letters_and_reconcile_finds_nothing() -> None:
    s = svc(mode="down", fail_first=None, max_attempts=2)
    receipt = s.submit(make_proposal(key=KEY))
    assert receipt.delivery_state == "dead_lettered"
    assert s.sink.ticket_count == 0

    results = s.dispatcher.reconcile()
    assert results[0]["action"] == "still_absent"

    # Operator retries after the outage is over; the record was never lost.
    s.sink.fault = FaultPlan(mode="ok", fail_first=0)
    outcome = s.dispatcher.deliver(receipt.ticket_id, retry_dead_letter=True)
    assert outcome["state"] == "delivered"
    assert s.store.get(receipt.ticket_id)["status"] == "delivered"
    assert s.store.count_by_key(KEY) == 1


def test_validation_refusal_writes_nothing() -> None:
    s = svc()
    bad = make_proposal(key=KEY)
    bad["target"]["connector_id"] = 7
    try:
        s.submit(bad)
    except ValidationError as exc:
        assert exc.code == "unknown_connector"
    else:
        raise AssertionError("expected a refusal for an unknown connector")
    assert s.store.total_writes() == 0
    assert s.store.total_outbox() == 0

    forbidden = make_proposal(key=KEY)
    forbidden["billing_ledger"] = "LN-1"
    try:
        s.submit(forbidden)
    except ValidationError as exc:
        assert exc.code == "forbidden_field"
    assert s.store.total_writes() == 0


def test_key_reuse_with_different_body_conflicts() -> None:
    s = svc()
    s.submit(make_proposal(key=KEY, summary="Contactor chatter on connector 1"))
    try:
        s.submit(make_proposal(key=KEY, summary="Cable damaged, replace whole assembly"))
    except IdempotencyConflict as exc:
        assert exc.key == KEY
    else:
        raise AssertionError("same key with a different body must be refused")
    assert s.store.count_by_key(KEY) == 1
    assert s.sink.ticket_count == 1


def test_pending_state_is_visible_not_hidden() -> None:
    s = svc(mode="down", fail_first=None, max_attempts=2)
    s.submit(make_proposal(key=KEY))
    queue = [q for q in s.queue_view() if q["state"] == "dead_lettered"]
    assert len(queue) == 1
    assert "budget" in (queue[0]["last_error"] or "")


if __name__ == "__main__":
    failures = 0
    ran = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            ran += 1
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001 - test runner
                failures += 1
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"\n{ran - failures}/{ran} passed")
    sys.exit(1 if failures else 0)
