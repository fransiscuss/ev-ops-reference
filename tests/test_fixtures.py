#!/usr/bin/env python3
"""Checks that the fixtures contain the cases the articles claim they contain.

Runs without pytest:  python3 tests/test_fixtures.py
Also collected by pytest.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "tools" / "gen_fixtures.py"


def generate(out: Path) -> dict:
    subprocess.run([sys.executable, str(GEN), "--out", str(out)], check=True, capture_output=True)
    return {
        "facts": json.loads((out / "events_ordered.json").read_text()),
        "delivered": json.loads((out / "events_delivered.json").read_text()),
        "manifest": json.loads((out / "manifest.json").read_text()),
    }


def digest(path: Path) -> str:
    h = hashlib.sha256()
    for name in ("events_ordered.json", "events_delivered.json", "manifest.json"):
        h.update((path / name).read_bytes())
    return h.hexdigest()


def test_deterministic() -> None:
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        generate(Path(a))
        generate(Path(b))
        assert digest(Path(a)) == digest(Path(b)), "same seed must produce byte-identical fixtures"


def test_envelope_fields() -> None:
    with tempfile.TemporaryDirectory() as d:
        data = generate(Path(d))
    required = {
        "event_id", "dedupe_key", "occurred_at", "ingested_at", "site_id",
        "charger_id", "connector_id", "seq", "transaction_id", "type", "payload",
    }
    for e in data["facts"]:
        missing = required - set(e)
        assert not missing, f"{e.get('event_id')} missing {missing}"
        datetime.fromisoformat(e["occurred_at"].replace("Z", "+00:00"))


def test_duplicates_share_dedupe_key() -> None:
    with tempfile.TemporaryDirectory() as d:
        data = generate(Path(d))
    facts, delivered = data["facts"], data["delivered"]
    assert len(delivered) == len(facts) + len(data["manifest"]["defects"]["duplicate_deliveries"])
    keys = [e["dedupe_key"] for e in delivered]
    dup_keys = {k for k in keys if keys.count(k) > 1}
    assert dup_keys, "expected at least one repeated dedupe_key"
    # same fact, different delivery identity
    for e in delivered:
        if e["event_id"].endswith(tuple(f"retry{n}" for n in range(1, 10))):
            matches = [f for f in facts if f["dedupe_key"] == e["dedupe_key"]]
            assert len(matches) == 1, f"duplicate {e['event_id']} maps to {len(matches)} facts"
            assert matches[0]["event_id"] != e["event_id"]


def test_out_of_order_within_connector() -> None:
    with tempfile.TemporaryDirectory() as d:
        data = generate(Path(d))
    delivered = data["delivered"]
    seen_regression = False
    last: dict[tuple[str, int], int] = {}
    for e in delivered:
        key = (e["charger_id"], e["connector_id"])
        if key in last and e["seq"] < last[key]:
            seen_regression = True
        last[key] = max(last.get(key, 0), e["seq"])
    assert seen_regression, "delivered stream is still perfectly ordered — defect injection failed"


def test_ambiguous_autocharge_window() -> None:
    with tempfile.TemporaryDirectory() as d:
        data = generate(Path(d))
    cases = data["manifest"]["defects"]["ambiguous_auto_charge"]
    assert cases, "no simultaneous plug-in case"
    for case in cases:
        used = {(c["charger_id"], c["connector_id"]) for c in case["connectors"]}
        assert len(used) == 2, "ambiguity needs two distinct connectors"
        assert case["window_seconds"] <= 90


def test_incomplete_session_present() -> None:
    with tempfile.TemporaryDirectory() as d:
        data = generate(Path(d))
    miss = data["manifest"]["defects"]["incomplete_session"]
    starts = [e for e in data["facts"] if e["transaction_id"] == miss["transaction_id"] and e["type"] == "TransactionStarted"]
    ends = [e for e in data["facts"] if e["transaction_id"] == miss["transaction_id"] and e["type"] == "TransactionEnded"]
    assert starts and not ends, "incomplete session should have a start and no end"


def test_late_authorize_present() -> None:
    with tempfile.TemporaryDirectory() as d:
        data = generate(Path(d))
    late = data["manifest"]["defects"]["late_authorize"]
    assert late, "expected one Authorize delivered after TransactionStarted"
    seq = [e for e in data["delivered"] if e["charger_id"] == late["charger_id"] and e["connector_id"] == late["connector_id"]]
    types = [e["type"] for e in seq]
    start = types.index("TransactionStarted")
    auth = types.index("Authorize")
    assert auth > start, "Authorize should arrive after TransactionStarted"


def test_no_clock_dependence() -> None:
    with tempfile.TemporaryDirectory() as d:
        data = generate(Path(d))
    years = {e["occurred_at"][:4] for e in data["facts"]}
    assert years == {"2026"}, f"fixtures must be frozen in time, got {years}"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    sys.exit(1 if failures else 0)
