"""AZ outage drill (Day 11 Task 1): AWS FIS cuts the AZ of the RDS primary for 5 minutes.

Run DURING a k6 run (tests/load/demo_loadtest.py), with the queue venv and AWS_PROFILE:

    python tests/dr/az_drill.py start      # picks the AZ of the RDS primary, starts FIS, waits
    python tests/dr/az_drill.py report     # lost orders, error rate, recovery -> JSON

Lost order = a payment mock-pay CAPTURED whose booking order is not `paid` after recovery
(target 0). mock-pay keeps orders in memory, so the captures are read from its logs in
CloudWatch (Container Insights): "order <id> created: … receipt <booking order id>" and
"order <id> captured by <payment>".
"""

# ruff: noqa: E501, S603, S607, S608, UP031, B905 -- operator tool (SQL params are bound, ids come from our own logs)
from __future__ import annotations

import json
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "load"))
import demo_loadtest as d  # noqa: E402 (tf outputs, kubectl, SQL helpers)

REGION = "ap-south-1"
STATE = Path(__file__).resolve().parent / ".az-drill.json"
ROOT = Path(__file__).resolve().parents[2]


def now() -> datetime:
    return datetime.now(UTC)


def start(_=None) -> None:
    o = d.tf()
    rds = boto3.client("rds", region_name=REGION)
    db = rds.describe_db_instances(DBInstanceIdentifier="surgegate-demo-pg")["DBInstances"][0]
    az = db["AvailabilityZone"]
    template = o["fis_experiment_templates"][az]
    fis = boto3.client("fis", region_name=REGION)
    exp = fis.start_experiment(
        experimentTemplateId=template,
        tags={"Project": "surgegate", "Env": "demo", "Component": "chaos"},
    )["experiment"]
    st = {
        "az": az,
        "secondary_az_before": db.get("SecondaryAvailabilityZone"),
        "experiment": exp["id"],
        "started_at": now().isoformat(),
    }
    STATE.write_text(json.dumps(st, indent=2))
    print(
        f"FIS {exp['id']}: cutting {az} (RDS primary) for 5 min + RDS failover; started {st['started_at']}"
    )
    while True:
        e = fis.get_experiment(id=exp["id"])["experiment"]
        status = e["state"]["status"]
        acts = {k: v["state"]["status"] for k, v in e.get("actions", {}).items()}
        print(f"{now():%H:%M:%S} {status} {acts}", flush=True)
        if status in ("completed", "stopped", "failed"):
            break
        time.sleep(20)
    db = rds.describe_db_instances(DBInstanceIdentifier="surgegate-demo-pg")["DBInstances"][0]
    st |= {
        "ended_at": now().isoformat(),
        "status": status,
        "reason": e["state"].get("reason"),
        "rds_primary_az_after": db["AvailabilityZone"],
    }
    STATE.write_text(json.dumps(st, indent=2))
    print(json.dumps(st, indent=2))


def captured_orders(t0: datetime, t1: datetime) -> dict[str, str]:
    """{mock order id: booking order id} for every payment mock-pay captured in [t0, t1]."""
    logs = boto3.client("logs", region_name=REGION)
    receipts, captured = {}, set()
    pages = logs.get_paginator("filter_log_events").paginate(
        logGroupName="/aws/containerinsights/surgegate-demo/application",
        startTime=int(t0.timestamp() * 1000),
        endTime=int(t1.timestamp() * 1000),
        filterPattern='?"receipt" ?"captured by"',
    )
    for page in pages:
        for ev in page["events"]:
            if "_mock-pay_" not in ev["logStreamName"]:
                continue
            msg = ev["message"]
            line = json.loads(msg).get("log", msg) if msg.startswith("{") else msg
            if m := re.search(r"order (order_\w+) created: .*receipt ([0-9a-f-]{36})", line):
                receipts[m.group(1)] = m.group(2)
            elif m := re.search(r"order (order_\w+) captured by", line):
                captured.add(m.group(1))
    return {o: receipts[o] for o in captured if o in receipts}


def report(_=None) -> None:
    st = json.loads(STATE.read_text())
    run = d.run_state()
    t0, t1 = datetime.fromisoformat(st["started_at"]), datetime.fromisoformat(st["ended_at"])
    window = (t0 - timedelta(minutes=10), t1 + timedelta(minutes=15))
    paid_at_capture = captured_orders(*window)
    ids = sorted(set(paid_at_capture.values()))
    pod = d.kubectl(
        "-n",
        "booking",
        "get",
        "pods",
        "-l",
        "app.kubernetes.io/name=booking-api",
        "--field-selector=status.phase=Running",
        "-o",
        "jsonpath={.items[0].metadata.name}",
    ).strip()
    code = (
        "from sqlalchemy import text\nfrom app.db import get_engine\nimport json\n"
        "ids = json.loads(%r)\n"
        "with get_engine().connect() as c:\n"
        "    rows = c.execute(text(\"SELECT id::text, status FROM orders WHERE id::text = ANY(:i)\"), {'i': ids}).all()\n"
        "print(json.dumps({r[0]: r[1] for r in rows}))\n"
    ) % json.dumps(ids)
    statuses = json.loads(
        d.kubectl(
            "-n", "booking", "exec", "-i", pod, "-c", "booking-api", "--", "python", "-", stdin=code
        )
        .strip()
        .splitlines()[-1]
    )
    lost = [i for i in ids if statuses.get(i) != "paid"]

    o = d.tf()
    cw = boto3.client("cloudwatch", region_name=REGION)
    dims = [
        {"Name": "LoadBalancer", "Value": o["alb_arn_suffix"]},
        {"Name": "TargetGroup", "Value": o["target_group_arn_suffix"]},
    ]

    def q(i, m, stat, d_=dims):
        return {
            "Id": i,
            "MetricStat": {
                "Metric": {"Namespace": "AWS/ApplicationELB", "MetricName": m, "Dimensions": d_},
                "Period": 60,
                "Stat": stat,
            },
        }

    r = cw.get_metric_data(
        MetricDataQueries=[
            q("req", "RequestCount", "Sum"),
            q("t5xx", "HTTPCode_Target_5XX_Count", "Sum"),
            q("p95", "TargetResponseTime", "p95"),
            q("e5xx", "HTTPCode_ELB_5XX_Count", "Sum", [dims[0]]),
        ],
        StartTime=window[0],
        EndTime=window[1],
    )
    series = {
        x["Id"]: dict(
            zip([t.astimezone(UTC).strftime("%H:%M") for t in x["Timestamps"]], x["Values"])
        )
        for x in r["MetricDataResults"]
    }
    minutes = sorted(set().union(*[s.keys() for s in series.values()]))
    per_min = [{"min": m, **{k: round(series[k].get(m, 0), 3) for k in series}} for m in minutes]
    cut = [p for p in per_min if t0.strftime("%H:%M") <= p["min"] <= t1.strftime("%H:%M")]
    req = sum(p["req"] for p in cut) or 1
    errors = sum(p["t5xx"] + p["e5xx"] for p in cut)
    healthy_after = next(
        (
            p["min"]
            for p in per_min
            if p["min"] > t1.strftime("%H:%M") and p["t5xx"] + p["e5xx"] == 0 and p["p95"] < 0.5
        ),
        None,
    )
    result = st | {
        "run": run.get("run"),
        "captured_payments": len(paid_at_capture),
        "booking_orders_found": len(statuses),
        "lost_orders": len(lost),
        "lost_order_ids": lost[:20],
        "error_rate_during_cut_pct": round(100 * errors / req, 2),
        "requests_during_cut": int(req),
        "errors_during_cut": int(errors),
        "first_healthy_minute_after_cut": healthy_after,
        "per_minute": per_min,
    }
    out = ROOT / "docs" / "progress" / "day-11" / f"az-drill-{run.get('run', 'x')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items() if k != "per_minute"}, indent=2))
    print(f"-> {out.relative_to(ROOT)}")


if __name__ == "__main__":
    {"start": start, "report": report}[sys.argv[1]]()
