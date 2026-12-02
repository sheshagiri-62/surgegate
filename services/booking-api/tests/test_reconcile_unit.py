"""Reconciliation: provider payments become the worker's webhook bodies (no DB needed)."""

import json

from app import reconcile


def test_captured_and_failed_payments_become_events():
    for status, kind in (("captured", "payment.captured"), ("failed", "payment.failed")):
        event = json.loads(
            reconcile.as_event({"id": "pay_1", "status": status, "order_id": "order_1"})
        )
        assert event["event"] == kind and event["source"] == "reconciliation"
        assert event["payload"]["payment"]["entity"]["id"] == "pay_1"


def test_other_states_are_skipped():
    assert reconcile.as_event({"id": "pay_1", "status": "authorized"}) is None
    assert reconcile.as_event({"id": "pay_1", "status": "refunded"}) is None
