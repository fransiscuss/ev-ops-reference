#!/usr/bin/env python3
"""Run the injected-failure scenarios and capture the evidence for article ev-01.

Writes to evidence/ev-01/:
  scenario_matrix.md        injected failure -> observed behaviour, with counts
  scenario_matrix.json      same, machine-readable
  timeout_after_commit.md   recovery timeline for the timeout-after-commit case
  control_no_idempotency.md what happens when the idempotency key is not enforced
  structured_log.jsonl      audit trail for the timeout scenario

Deterministic: virtual clock, fixed keys, in-memory database. Regenerate, do not edit.
"""
from __future__ import annotations

import argparse
import json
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
from agent_write.clock import BASE  # noqa: E402
from agent_write.store import utc  # noqa: E402

KEY = "prop-9c41e7a2b6d0"
KEY_B = "prop-1f88d3c05ae2"
KEY_C = "prop-5b27ac91d4e8"
KEY_D = "prop-26e0ba47c913"


def new_service(*, mode: str = "ok", fail_first: int | None = 0, max_attempts: int = 4) -> WriteService:
    return WriteService(
        sink=SyntheticWorkOrderSink(fault=FaultPlan(mode=mode, fail_first=fail_first)),
        max_attempts=max_attempts,
    )


def counts(svc: WriteService, key: str | None) -> dict:
    return {
        "records_for_key": svc.store.count_by_key(key) if key else svc.store.total_writes(),
        "records_total": svc.store.total_writes(),
        "outbox_rows": svc.store.total_outbox(),
        "sink_tickets": svc.sink.ticket_count,
        "sink_calls": len(svc.sink.received_calls),
        "sink_applies": len(svc.sink.applied_calls),
    }


def scenario_duplicate() -> dict:
    svc = new_service()
    receipts = [svc.submit(make_proposal(key=KEY)) for _ in range(3)]
    return {
        "id": "S1",
        "injected": "Same proposal delivered 3 times, same idempotency key, identical body",
        "receipts": [r.to_dict() for r in receipts],
        "counts": counts(svc, KEY),
        "final_state": svc.store.get(receipts[0].ticket_id)["status"],
        "verdict": "one record, one sink ticket; 2 replays that did not call the sink",
    }


def scenario_timeout() -> dict:
    svc = new_service()
    first = None
    try:
        svc.submit(make_proposal(key=KEY_B), simulate_response_lost=True)
    except SimulatedTimeout as exc:
        first = exc.receipt
    else:
        raise RuntimeError("expected SimulatedTimeout; the crash injection did not fire")

    # The caller backs off before retrying; that delay belongs in the timeline.
    svc.clock.advance(12.0)
    retry = svc.submit(make_proposal(key=KEY_B))
    return {
        "id": "S2",
        "injected": "Commit and sink accept succeed, response never reaches the caller",
        "first_attempt_receipt": first.to_dict(),
        "retry_receipt": retry.to_dict(),
        "counts": counts(svc, KEY_B),
        "final_state": svc.store.get(retry.ticket_id)["status"],
        "verdict": "retry reused the committed record; no second sink call",
        "_timeline": (retry.ticket_id, svc.store.audit_for(retry.ticket_id)),
    }


def scenario_ack_lost() -> dict:
    svc = new_service(mode="apply_then_error", fail_first=1)
    receipt = svc.submit(make_proposal(key=KEY_C))
    return {
        "id": "S3",
        "injected": "Sink applies the ticket, then the acknowledgement is lost (first call only)",
        "receipt": receipt.to_dict(),
        "counts": counts(svc, KEY_C),
        "final_state": svc.store.get(receipt.ticket_id)["status"],
        "verdict": f"delivered after {receipt.attempts} calls; applied once because the sink dedupes on outbox id",
    }


def scenario_sink_down_recovered() -> dict:
    svc = new_service(mode="down", fail_first=3, max_attempts=5)
    receipt = svc.submit(make_proposal(key=KEY_D))
    return {
        "id": "S4",
        "injected": "Downstream connector refuses the first 3 calls, then recovers",
        "receipt": receipt.to_dict(),
        "counts": counts(svc, KEY_D),
        "final_state": svc.store.get(receipt.ticket_id)["status"],
        "verdict": f"delivered on attempt {receipt.attempts} of a 5-attempt budget",
    }


def scenario_dead_letter_reconcile() -> dict:
    svc = new_service(mode="apply_then_error", fail_first=None, max_attempts=3)
    receipt = svc.submit(make_proposal(key=KEY))
    before = counts(svc, KEY)
    reconcile = svc.dispatcher.reconcile()
    after = counts(svc, KEY)
    return {
        "id": "S5",
        "injected": "Sink applies every call but never acknowledges; dispatch budget is 3",
        "receipt": receipt.to_dict(),
        "counts_before_reconcile": before,
        "reconcile": reconcile,
        "counts_after_reconcile": after,
        "final_state": svc.store.get(receipt.ticket_id)["status"],
        "verdict": "dead-lettered record settled by reading the sink, with no extra sink write",
    }


def scenario_key_conflict() -> dict:
    svc = new_service()
    svc.submit(make_proposal(key=KEY))
    try:
        svc.submit(make_proposal(key=KEY, summary="Cable damaged, replace the whole assembly"))
    except IdempotencyConflict as exc:
        observed = str(exc)
    else:
        observed = "NO ERROR — the conflict rule failed"
    return {
        "id": "S6",
        "injected": "Same key reused with a different body",
        "observed": observed,
        "counts": counts(svc, KEY),
        "final_state": "first record delivered; second submission refused",
        "verdict": "refused with a conflict; the first record stands untouched",
    }


def scenario_validation() -> dict:
    svc = WriteService()
    cases = []
    bad_connector = make_proposal(key=KEY)
    bad_connector["target"]["connector_id"] = 7
    cases.append(("unknown connector", bad_connector))
    forbidden = make_proposal(key=KEY_B)
    forbidden["billing_ledger"] = "LN-0001"
    cases.append(("agent sets a ledger field", forbidden))
    cases.append(("malformed idempotency key", make_proposal(key="short")))

    outcomes = []
    for label, proposal in cases:
        try:
            svc.submit(proposal)
        except ValidationError as exc:
            outcomes.append({"case": label, "code": exc.code, "detail": exc.detail})
        else:
            outcomes.append({"case": label, "code": "ACCEPTED", "detail": "the refusal rule failed"})
    return {
        "id": "S7",
        "injected": "Three invalid proposals",
        "refusals": outcomes,
        "counts": counts(svc, None),
        "final_state": "no rows written",
        "verdict": "every refusal left zero records, zero outbox rows, zero sink calls",
    }


def scenario_control() -> dict:
    svc = new_service()
    svc.dedupe_enabled = False  # control only: the production path never runs this way
    receipts = [svc.submit(make_proposal(key=KEY)) for _ in range(3)]
    c = counts(svc, None)
    return {
        "id": "C1",
        "injected": "Control: the same 3 deliveries with idempotency enforcement switched off",
        "receipts": [r.to_dict() for r in receipts],
        "counts": c,
        "final_state": "3 records, 3 tickets",
        "verdict": "three records and three sink tickets — the shape of the original bug",
    }


def render_matrix(results: list[dict]) -> str:
    lines = [
        "# Injected failure vs observed behaviour",
        "",
        "Synthetic run of `agent_write` against a fake ticketing sink. Generated by",
        "`tools/run_agent_write_scenarios.py`; regenerate, do not edit.",
        "",
        "| Case | Failure injected | Rows for key | Outbox | Sink tickets | Sink calls | Attempts | Final state |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        c = r.get("counts") or r.get("counts_after_reconcile") or {}
        attempts = (
            (r.get("receipt") or {}).get("attempts")
            or (r.get("retry_receipt") or {}).get("attempts")
            or (r.get("receipts") or [{}])[0].get("attempts")
            or "—"
        )
        lines.append(
            f"| {r['id']} | {r['injected']} | {c.get('records_for_key', '—')} | "
            f"{c.get('outbox_rows', '—')} | {c.get('sink_tickets', '—')} | "
            f"{c.get('sink_calls', '—')} | {attempts} | {r.get('final_state', '—')} |"
        )
    lines += ["", "## What each row means", ""]
    for r in results:
        lines.append(f"- **{r['id']}** — {r['verdict']}")
    lines += [
        "",
        "Notes on reading this table:",
        "",
        "- S5 was `dead_lettered` when the dispatch budget ran out; the row shows the state *after* the",
        "  reconciliation read, and `scenario_matrix.json` carries both snapshots.",
        "- C1 is a control run with dedupe switched off. It exists so the S1 assertion has something to",
        "  fail against; it is not a supported configuration.",
        "- The clock is synthetic. No wall-clock timing, rate or availability is being measured here.",
        "",
    ]
    return "\n".join(lines)


def timeline_markdown(ticket_id: str, rows: list[dict]) -> str:
    lines = [
        "# Timeout after commit — recovery timeline",
        "",
        f"Ticket `{ticket_id}`. Virtual clock, base {utc(BASE)}. Synthetic: no real system was called.",
        "",
        "| at (UTC) | actor | action | detail |",
        "|---|---|---|---|",
    ]
    for row in rows:
        lines.append(f"| {row['at']} | {row['actor']} | {row['action']} | {row['detail'] or ''} |")
    lines += [
        "",
        "The gap between `response_lost` and `replay` is the caller's 12-second backoff.",
        "There is no second `delivered` row because the sink was not called twice.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "evidence" / "ev-01"))
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    results = [
        scenario_duplicate(),
        scenario_timeout(),
        scenario_ack_lost(),
        scenario_sink_down_recovered(),
        scenario_dead_letter_reconcile(),
        scenario_key_conflict(),
        scenario_validation(),
        scenario_control(),
    ]
    timeline = results[1].pop("_timeline")

    matrix_md = render_matrix(results)
    print(matrix_md)
    print("Timeline (S2 timeout after commit)")
    for row in timeline[1]:
        print(f"  {row['at']}  {row['actor']:<10} {row['action']:<18} {row['detail'] or ''}")

    (out / "scenario_matrix.md").write_text(matrix_md, encoding="utf-8")
    (out / "scenario_matrix.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    (out / "timeline_s2.txt").write_text("\n".join(
        f"{row['at']} {row['actor']} {row['action']} {row['detail'] or ''}" for row in timeline[1]
    ) + "\n", encoding="utf-8")
    (out / "timeout_after_commit.md").write_text(timeline_markdown(*timeline), encoding="utf-8")
    (out / "control_no_idempotency.md").write_text(
        "# Control run — idempotency disabled\n\n"
        "```json\n" + json.dumps(results[-1], indent=2) + "\n```\n\n"
        "Three deliveries, three records, three sink tickets. This is the run the S1 test\n"
        "is written to fail against.\n",
        encoding="utf-8",
    )
    with (out / "structured_log.jsonl").open("w", encoding="utf-8") as fh:
        for row in timeline[1]:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    print(f"\nwritten: {out}")


if __name__ == "__main__":
    main()
