"""Agent-proposed writes behind a validating facade (article 1).

Public surface: `WriteService`, `make_proposal`, and the fault-injecting sink.
Synthetic data only; see README.
"""
from .clock import Clock
from .dispatcher import Dispatcher
from .facade import IdempotencyConflict, Receipt, SimulatedTimeout, WriteService, make_proposal
from .sink import FaultPlan, SinkAckLost, SinkUnavailable, SyntheticWorkOrderSink
from .store import Store, ticket_id_for
from .validation import ASSETS, ValidationError, validate

__all__ = [
    "ASSETS",
    "Clock",
    "Dispatcher",
    "FaultPlan",
    "IdempotencyConflict",
    "Receipt",
    "SimulatedTimeout",
    "SinkAckLost",
    "SinkUnavailable",
    "Store",
    "SyntheticWorkOrderSink",
    "ValidationError",
    "WriteService",
    "make_proposal",
    "ticket_id_for",
    "validate",
]
