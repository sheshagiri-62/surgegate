"""Slow-request log: one JSON line with thread + DB-pool pressure for requests over the limit."""

import json

from fastapi.testclient import TestClient

from app import main


def capture(monkeypatch):
    lines = []
    monkeypatch.setattr(main._slow_log, "warning", lambda msg: lines.append(json.loads(msg)))
    return lines


def test_slow_requests_are_logged_with_pressure(monkeypatch):
    lines = capture(monkeypatch)
    monkeypatch.setattr(main, "_SLOW_MS", 0.0)  # everything counts as slow
    assert TestClient(main.app).get("/healthz").status_code == 200
    line = lines[-1]
    assert line["route"] == "/healthz" and line["status"] == 200 and line["slow_request"] >= 0
    assert line["threads_total"] == 40 and "threads_busy" in line


def test_fast_requests_are_not_logged(monkeypatch):
    lines = capture(monkeypatch)
    TestClient(main.app).get("/healthz")
    assert lines == []
