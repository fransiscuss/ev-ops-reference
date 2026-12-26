#!/usr/bin/env python3
"""Deterministic synthetic EV charging event fixtures.

Fictional operator "Harbour Watt". Every identifier is invented; see README.

Outputs (in --out):
  events_ordered.json     the facts, ordered per connector by device seq
  events_delivered.json   what the platform actually received (dups, re-ordering, gaps)
  manifest.json           counts and the exact list of defects injected

The generator is deterministic: no clock reads, no randomness without a fixed seed.
The same seed must always produce byte-identical files, because article evidence is
quoted from these files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

SEED = 20260101
OPERATOR = "Harbour Watt (fictional)"
BASE_TIME = datetime(2026, 3, 2, 22, 0, 0, tzinfo=timezone.utc)
SITES = [
    {"site_id": "SITE-NTH-01", "chargers": ["CHG-01", "CHG-02"]},
    {"site_id": "SITE-NTH-02", "chargers": ["CHG-03"]},
]
CONNECTORS = [1, 2]
# Locally administered MAC range (02:...) — synthetic vehicles, not real hardware.
VEHICLES = [
    ("VEH-A", "02:00:5e:10:00:01"),
    ("VEH-B", "02:00:5e:10:00:02"),
    ("VEH-C", "02:00:5e:10:00:03"),
]


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def dedupe_key(charger_id: str, connector_id: int, event_type: str, seq: int) -> str:
    raw = f"{charger_id}|{connector_id}|{event_type}|{seq}".encode()
    return hashlib.sha1(raw).hexdigest()


def event(
    *,
    charger_id: str,
    site_id: str,
    connector_id: int,
    seq: int,
    event_type: str,
    occurred_at: datetime,
    ingested_delay_s: int,
    transaction_id: int | None = None,
    id_token: dict | None = None,
    ev_mac: str | None = None,
    payload: dict | None = None,
) -> dict:
    return {
        "event_id": f"{charger_id}-{connector_id}-{seq:04d}",
        "dedupe_key": dedupe_key(charger_id, connector_id, event_type, seq),
        "occurred_at": iso(occurred_at),
        "ingested_at": iso(occurred_at + timedelta(seconds=ingested_delay_s)),
        "site_id": site_id,
        "charger_id": charger_id,
        "connector_id": connector_id,
        "seq": seq,
        "transaction_id": transaction_id,
        "type": event_type,
        "id_token": id_token,
        "ev_mac": ev_mac,
        "payload": payload or {},
    }


def build_session(session: dict) -> list[dict]:
    """One plug-in cycle: status -> authorise -> start -> meter -> end -> status."""
    charger_id = session["charger_id"]
    site_id = session["site_id"]
    connector_id = session["connector_id"]
    seq = session["seq_start"]
    t0 = session["t0"]
    tx = session["transaction_id"]
    mac = session["ev_mac"]
    jitter = session["jitter"]

    out: list[dict] = []

    def add(event_type, offset_s, **kw):
        nonlocal seq
        out.append(
            event(
                charger_id=charger_id,
                site_id=site_id,
                connector_id=connector_id,
                seq=seq,
                event_type=event_type,
                occurred_at=t0 + timedelta(seconds=offset_s),
                ingested_delay_s=jitter,
                **kw,
            )
        )
        seq += 1

    add("StatusNotification", 0, payload={"status": "Occupied", "errorCode": "NoError"})
    add("Authorize", 38 + jitter % 7, ev_mac=mac, payload={"status": "Accepted"})
    add("TransactionStarted", 55, transaction_id=tx, ev_mac=mac, payload={"meterStart": session["meter_start"]})
    add(
        "MeterValues",
        300,
        transaction_id=tx,
        payload={"energy_wh": session["meter_start"] + 4200, "power_w": 11000, "soc": 41},
    )
    add(
        "MeterValues",
        900,
        transaction_id=tx,
        payload={"energy_wh": session["meter_start"] + 12800, "power_w": 11000, "soc": 63},
    )
    if not session.get("drop_end"):
        add("TransactionEnded", 2100, transaction_id=tx, payload={"meterStop": session["meter_start"] + 21400, "reason": "Local"})
        add("StatusNotification", 2160, payload={"status": "Available", "errorCode": "NoError"})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/fixtures")
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    sessions: list[dict] = []
    tx_id = 9001
    for si, site in enumerate(SITES):
        for ci, charger in enumerate(site["chargers"]):
            for connector in CONNECTORS:
                for slot in range(2):
                    veh_name, veh_mac = VEHICLES[(si + ci + connector + slot) % len(VEHICLES)]
                    sessions.append(
                        {
                            "site_id": site["site_id"],
                            "charger_id": charger,
                            "connector_id": connector,
                            "seq_start": 1 + slot * 10,
                            "t0": BASE_TIME + timedelta(hours=si * 3 + ci * 2, minutes=slot * 47 + connector * 5),
                            "transaction_id": tx_id,
                            "ev_mac": veh_mac,
                            "meter_start": 1000 + (tx_id % 97) * 10,
                            "jitter": 1 + (tx_id % 5),
                            "vehicle": veh_name,
                        }
                    )
                    tx_id += 1

    # Defect 1 — two connectors at the same site claim one vehicle inside the waiting window.
    ambiguous = []
    first = sessions[0]
    twin = sessions[2]          # same charger, other connector, same site
    twin["t0"] = first["t0"] + timedelta(seconds=41)
    twin["ev_chain"] = first["ev_mac"]
    twin["ev_mac"] = first["ev_mac"]
    ambiguous.append(
        {
            "site_id": first["site_id"],
            "vehicle_mac": first["ev_mac"],
            "connectors": [
                {"charger_id": first["charger_id"], "connector_id": first["connector_id"], "plugged_at": iso(first["t0"])},
                {"charger_id": twin["charger_id"], "connector_id": twin["connector_id"], "plugged_at": iso(twin["t0"])},
            ],
            "window_seconds": 41,
        }
    )

    # Defect 2 — one session never ends (cable pulled, charger offline before the stop message).
    incomplete = sessions[-1]
    incomplete["drop_end"] = True

    facts: list[dict] = []
    for session in sessions:
        facts.extend(build_session(session))
    facts.sort(key=lambda e: (e["charger_id"], e["connector_id"], e["seq"]))

    delivered = [dict(e) for e in facts]
    duplicates: list[dict] = []
    dup_ids: set[str] = set()

    # Defect 3 — re-delivery: same fact, new event_id, later ingested_at.
    for idx in sorted(rng.sample(range(len(facts)), 4)):
        src = facts[idx]
        dup = dict(src)
        dup["event_id"] = src["event_id"] + f"-retry{len(duplicates) + 1}"
        dup["ingested_at"] = iso(
            datetime.fromisoformat(src["ingested_at"].replace("Z", "+00:00")) + timedelta(seconds=90 + len(duplicates) * 7)
        )
        duplicates.append({"original": src["event_id"], "duplicate": dup["event_id"], "dedupe_key": src["dedupe_key"]})
        dup_ids.add(dup["event_id"])
        delivered.append(dup)

    # Defect 4 — out-of-order arrival: adjacent MeterValues arrive swapped, per connector.
    swaps = []
    by_connector: dict[tuple[str, int], list[int]] = {}
    for i, e in enumerate(delivered):
        if e["event_id"] in dup_ids:
            continue
        by_connector.setdefault((e["charger_id"], e["connector_id"]), []).append(i)
    for key in sorted(by_connector)[:3]:
        idxs = [i for i in by_connector[key] if delivered[i]["type"] == "MeterValues"]
        if len(idxs) >= 2:
            a, b = idxs[0], idxs[1]
            delivered[a], delivered[b] = delivered[b], delivered[a]
            swaps.append(
                {
                    "charger_id": key[0],
                    "connector_id": key[1],
                    "swapped": [delivered[b]["event_id"], delivered[a]["event_id"]],
                }
            )

    # Defect 5 — Authorize arrives after TransactionStarted (reconnect, buffered device queue).
    late_auth = None
    for i, e in enumerate(delivered):
        if e["type"] == "TransactionStarted" and i > 0 and delivered[i - 1]["type"] == "Authorize":
            if delivered[i - 1]["charger_id"] == e["charger_id"]:
                delivered[i - 1], delivered[i] = delivered[i], delivered[i - 1]
                late_auth = {
                    "transaction_id": e["transaction_id"],
                    "charger_id": e["charger_id"],
                    "connector_id": e["connector_id"],
                    "authorize_after_start": True,
                }
                break

    manifest = {
        "operator": OPERATOR,
        "synthetic": True,
        "seed": args.seed,
        "generated_by": "tools/gen_fixtures.py",
        "counts": {
            "facts": len(facts),
            "deliveries": len(delivered),
            "sessions": len(sessions),
            "connectors": len({(s["charger_id"], s["connector_id"]) for s in sessions}),
        },
        "defects": {
            "duplicate_deliveries": duplicates,
            "out_of_order_swaps": swaps,
            "ambiguous_auto_charge": ambiguous,
            "late_authorize": late_auth,
            "incomplete_session": {
                "transaction_id": incomplete["transaction_id"],
                "charger_id": incomplete["charger_id"],
                "connector_id": incomplete["connector_id"],
                "missing": "TransactionEnded",
            },
        },
    }

    (out_dir / "events_ordered.json").write_text(json.dumps(facts, indent=1) + "\n", encoding="utf-8")
    (out_dir / "events_delivered.json").write_text(json.dumps(delivered, indent=1) + "\n", encoding="utf-8")
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")

    print(f"facts={len(facts)} deliveries={len(delivered)} duplicates={len(duplicates)}")
    print(f"swaps={len(swaps)} ambiguous={len(ambiguous)} late_authorize={bool(late_auth)}")
    print(f"written to {out_dir.resolve()}")


if __name__ == "__main__":
    main()
