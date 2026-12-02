"""Payment reconciliation (Day 12): don't depend on the webhook arriving.

Every RECONCILE_EVERY (CronJob, 2 min): orders still `pending` that have a provider order and
are older than RECONCILE_AFTER_SECONDS (default 120) -> ask the provider for that order's
payments (GET /v1/orders/{id}/payments) -> feed each captured/failed payment through the SAME
exactly-once path as a webhook (order_worker.process: one payment row per provider payment id,
the late-payment rule, refunds). A webhook that arrives later is then a `duplicate`.

Day 11 AZ drill: a webhook got a 502 right after the outage and was never retried, so a paid
order stayed pending until it was re-sent by hand. mock-pay now retries too; this is the second
line of defence (Razorpay itself recommends reconciling).

No DB connection is held during the provider calls (Day 11 lesson): the candidates are read and
the transaction ended first, and each payment is processed in its own short session.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import order_worker
from app.models import Order, OrderStatus
from app.payments import PaymentProvider, ProviderError

log = logging.getLogger("app.reconcile")

AFTER_SECONDS = int(os.getenv("RECONCILE_AFTER_SECONDS", "120"))
MAX_AGE_HOURS = int(os.getenv("RECONCILE_MAX_AGE_HOURS", "24"))
BATCH = int(os.getenv("RECONCILE_BATCH", "200"))


def candidates(session_factory, now: datetime) -> list[tuple[str, str]]:
    """(order id, provider order id) of pending orders old enough to ask about."""
    with session_factory() as db:
        rows = db.execute(
            select(Order.id, Order.provider_order_id)
            .where(
                Order.status == OrderStatus.PENDING,
                Order.provider_order_id.is_not(None),
                Order.created_at < now - timedelta(seconds=AFTER_SECONDS),
                Order.created_at > now - timedelta(hours=MAX_AGE_HOURS),
            )
            .order_by(Order.created_at)
            .limit(BATCH)
        ).all()
        db.commit()
    return [(str(r[0]), r[1]) for r in rows]


def as_event(payment: dict) -> bytes | None:
    """A provider payment as the webhook body the worker understands (None: nothing to do)."""
    kind = {"captured": "payment.captured", "failed": "payment.failed"}.get(payment.get("status"))
    if kind is None:
        return None
    event = {
        "entity": "event",
        "event": kind,
        "contains": ["payment"],
        "payload": {"payment": {"entity": payment}},
        "created_at": int(time.time()),
        "source": "reconciliation",
    }
    return json.dumps(event, separators=(",", ":")).encode()


def reconcile(session_factory, provider: PaymentProvider, now: datetime | None = None) -> Counter:
    now = now or datetime.now(UTC)
    results: Counter = Counter()
    for order_id, provider_order_id in candidates(session_factory, now):
        try:
            payments = provider.order_payments(provider_order_id)  # no DB connection held
        except ProviderError:
            results["provider_unavailable"] += 1
            continue
        if not payments:
            results["no_payment_yet"] += 1
        for payment in payments:
            raw = as_event(payment)
            if raw is None:
                continue
            with session_factory() as db:
                outcome = order_worker.process(db, provider, raw)  # the exactly-once path
            results[outcome.result] += 1
            log.info(
                json.dumps(
                    {"reconciled": order_id, "payment": payment.get("id"), "result": outcome.result}
                )
            )
    return results


def main() -> None:  # pragma: no cover - runs as the CronJob
    from app.db import _session_factory
    from app.payments import get_provider
    from app.telemetry import setup_logging

    setup_logging()
    results = reconcile(_session_factory(), get_provider())
    log.info(json.dumps({"reconcile_run": dict(results)}))


if __name__ == "__main__":  # pragma: no cover
    main()
