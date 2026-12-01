"""Slow-request log: one JSON line with thread + DB-pool pressure for requests over the limit."""

import json
import logging

from fastapi.testclient import TestClient

from app import main


def test_slow_requests_are_logged_with_pressure(monkeypatch, caplog):
    monkeypatch.setattr(main, "_SLOW_MS", 0.0)  # everything counts as slow
    with caplog.at_level(logging.WARNING, logger="app.slow"):
        assert TestClient(main.app).get("/healthz").status_code == 200
    line = json.loads(next(r.getMessage() for r in caplog.records if r.name == "app.slow"))
    assert line["route"] == "/healthz" and line["status"] == 200 and line["slow_request"] >= 0
    assert line["threads_total"] == 40 and "threads_busy" in line


def test_fast_requests_are_not_logged(caplog):
    with caplog.at_level(logging.WARNING, logger="app.slow"):
        TestClient(main.app).get("/healthz")
    assert not [r for r in caplog.records if r.name == "app.slow"]
