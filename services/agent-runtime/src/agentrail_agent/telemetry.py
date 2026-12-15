"""Telemetry: structured JSON events and Prometheus counters (ADR-039).

Events never carry signatures, keys, payment headers or resource bodies: fields with those names are dropped
before anything is written, whatever the caller passes.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Final

from agentrail_shared.metrics import Registry

_SECRET_FIELDS: Final = frozenset(
    {"signature", "key", "private_key", "session_key", "password", "payment_signature", "body"}
)

log = logging.getLogger("agentrail.agent")


class Telemetry:
    def __init__(self, registry: Registry | None = None) -> None:
        self.registry = registry or Registry()
        r = self.registry
        self.payments = r.counter("agent_payments_total", "x402 payments by outcome")
        self.paid = r.counter("agent_paid_base_units_total", "Settled payment volume (token base units)")
        self.tool_calls = r.counter("agent_tool_calls_total", "Tool calls by tool and outcome")
        self.llm_tokens = r.counter("agent_llm_tokens_total", "LLM tokens by direction")
        self.events: list[dict[str, Any]] = []  # in-process trail of this run (tests, run reports)

    def event(self, name: str, **fields: Any) -> None:
        clean = {k: v for k, v in fields.items() if k.lower() not in _SECRET_FIELDS}
        record = {"event": name, "ts": round(time.time(), 3), **clean}
        self.events.append(record)
        log.info(json.dumps(record, default=str, sort_keys=True))
