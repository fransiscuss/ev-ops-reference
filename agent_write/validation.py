"""Validation layer for agent-proposed writes.

The facade accepts a small, closed schema. Anything outside it is rejected before
any state is written, so a rejected proposal never consumes an idempotency key.

Synthetic asset directory only — mirrors the sites/chargers in tools/gen_fixtures.py.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

# Fictional operator "Harbour Watt". Same identifiers the fixture generator emits.
ASSETS: dict[str, dict[int, list[str]]] = {
    "SITE-NTH-01": {1: ["CHG-01", "CHG-02"], 2: ["CHG-01", "CHG-02"]},
    "SITE-NTH-02": {1: ["CHG-03"], 2: ["CHG-03"]},
}

INTENTS = {"create_maintenance_ticket"}
PRIORITIES = {"low", "normal", "high"}

TOP_LEVEL_ALLOWED = {
    "idempotency_key",
    "intent",
    "target",
    "priority",
    "summary",
    "evidence_refs",
    "requested_by",
}
# Fields an agent is never allowed to set, even as no-ops. Passing one is a bug in
# the tool, not a preference, so the facade refuses rather than ignoring it.
FORBIDDEN_FIELDS = {
    "dispatch_state",
    "ticket_status",
    "billing_ledger",
    "invoice_id",
    "amount",
    "approved_by",
}

KEY_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
SUMMARY_MAX = 280


@dataclass
class ValidationError(Exception):
    code: str
    detail: str
    field_name: str | None = None

    def __str__(self) -> str:  # noqa: D105
        return f"{self.code}: {self.detail}" + (f" (field={self.field_name})" if self.field_name else "")


@dataclass
class ValidatedProposal:
    idempotency_key: str
    intent: str
    site_id: str
    charger_id: str
    connector_id: int
    priority: str
    summary: str
    evidence_refs: list[str]
    requested_by: dict[str, Any]
    fingerprint: str = field(init=False)

    def __post_init__(self) -> None:
        canonical = {
            "intent": self.intent,
            "site_id": self.site_id,
            "charger_id": self.charger_id,
            "connector_id": self.connector_id,
            "priority": self.priority,
            "summary": self.summary,
            "evidence_refs": sorted(self.evidence_refs),
        }
        raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        self.fingerprint = hashlib.sha256(raw.encode()).hexdigest()[:16]


def validate(proposal: dict[str, Any]) -> ValidatedProposal:
    """Return a normalised proposal or raise ValidationError (first failure wins)."""
    if not isinstance(proposal, dict):
        raise ValidationError("not_an_object", "proposal must be a JSON object")

    unknown = set(proposal) - TOP_LEVEL_ALLOWED - FORBIDDEN_FIELDS
    if unknown:
        raise ValidationError("unknown_field", f"fields not in schema: {sorted(unknown)}")
    forbidden = set(proposal) & FORBIDDEN_FIELDS
    if forbidden:
        raise ValidationError(
            "forbidden_field",
            f"agent may not set {sorted(forbidden)}; the ledger owns that state",
        )

    key = proposal.get("idempotency_key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        # Deliberately not repaired: a malformed key is a caller bug.
        raise ValidationError(
            "bad_idempotency_key",
            "idempotency_key must be 16-64 chars of [A-Za-z0-9_-]",
            "idempotency_key",
        )

    intent = proposal.get("intent")
    if intent not in INTENTS:
        raise ValidationError("bad_intent", f"intent must be one of {sorted(INTENTS)}", "intent")

    target = proposal.get("target")
    if not isinstance(target, dict):
        raise ValidationError("bad_target", "target object required", "target")
    site_id = target.get("site_id")
    charger_id = target.get("charger_id")
    connector_id = target.get("connector_id")
    if site_id not in ASSETS:
        raise ValidationError("unknown_site", f"{site_id!r} is not a known site", "target.site_id")
    if not isinstance(connector_id, int) or connector_id not in ASSETS[site_id]:
        raise ValidationError("unknown_connector", f"connector {connector_id!r} not at {site_id}", "target.connector_id")
    if charger_id not in ASSETS[site_id][connector_id]:
        raise ValidationError(
            "charger_connector_mismatch",
            f"{charger_id!r} has no connector {connector_id} at {site_id}",
            "target.charger_id",
        )

    priority = proposal.get("priority", "normal")
    if priority not in PRIORITIES:
        raise ValidationError("bad_priority", f"priority must be one of {sorted(PRIORITIES)}", "priority")

    summary = proposal.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ValidationError("bad_summary", "summary required", "summary")
    if len(summary) > SUMMARY_MAX:
        raise ValidationError("summary_too_long", f"summary exceeds {SUMMARY_MAX} chars", "summary")

    refs = proposal.get("evidence_refs", [])
    if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
        raise ValidationError("bad_evidence", "evidence_refs must be a list of strings", "evidence_refs")

    requested_by = proposal.get("requested_by")
    if not isinstance(requested_by, dict) or requested_by.get("type") != "agent":
        raise ValidationError("bad_caller", "requested_by.type must be 'agent'", "requested_by")
    if not isinstance(requested_by.get("id"), str) or not requested_by["id"]:
        raise ValidationError("bad_caller", "requested_by.id required", "requested_by.id")

    return ValidatedProposal(
        idempotency_key=key,
        intent=intent,
        site_id=site_id,
        charger_id=charger_id,
        connector_id=connector_id,
        priority=priority,
        summary=summary.strip(),
        evidence_refs=list(refs),
        requested_by=dict(requested_by),
    )
