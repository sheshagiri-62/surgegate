"""RDS restore drill (Day 11 Task 2): point-in-time restore of the demo database to a NEW
instance; the time until it is `available` is the RTO. The restored instance is deleted after.

    python tests/dr/restore_drill.py      # queue venv, AWS_PROFILE=surgegate

Same subnet group and security group as the source, single-AZ db.t4g.micro (~$0.02/h while
it exists), not public, deletion without a final snapshot (it is a copy). RPO = how old the
latest restorable time was when the restore started (continuous backups: ~5 minutes).
"""

# ruff: noqa: E501
from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import boto3

REGION = "ap-south-1"
SOURCE = "surgegate-demo-pg"
ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    rds = boto3.client("rds", region_name=REGION)
    src = rds.describe_db_instances(DBInstanceIdentifier=SOURCE)["DBInstances"][0]
    target = f"{SOURCE}-restore-{datetime.now(UTC):%m%d%H%M}"
    latest = src["LatestRestorableTime"]
    t0 = datetime.now(UTC)
    rds.restore_db_instance_to_point_in_time(
        SourceDBInstanceIdentifier=SOURCE,
        TargetDBInstanceIdentifier=target,
        UseLatestRestorableTime=True,
        DBInstanceClass="db.t4g.micro",
        MultiAZ=False,
        PubliclyAccessible=False,
        DBSubnetGroupName=src["DBSubnetGroup"]["DBSubnetGroupName"],
        VpcSecurityGroupIds=[g["VpcSecurityGroupId"] for g in src["VpcSecurityGroups"]],
        DeletionProtection=False,
        CopyTagsToSnapshot=False,
        Tags=[
            {"Key": "Project", "Value": "surgegate"},
            {"Key": "Env", "Value": "demo"},
            {"Key": "Component", "Value": "dr-drill"},
        ],
    )
    print(
        f"{t0:%H:%M:%S} restoring {SOURCE} @ latest restorable {latest:%H:%M:%S} -> {target}",
        flush=True,
    )
    status = ""
    while status != "available":
        time.sleep(30)
        status = rds.describe_db_instances(DBInstanceIdentifier=target)["DBInstances"][0][
            "DBInstanceStatus"
        ]
        print(f"{datetime.now(UTC):%H:%M:%S} {status}", flush=True)
    t1 = datetime.now(UTC)
    restored = rds.describe_db_instances(DBInstanceIdentifier=target)["DBInstances"][0]
    result = {
        "source": SOURCE,
        "target": target,
        "restore_started": t0.isoformat(),
        "available_at": t1.isoformat(),
        "rto_minutes": round((t1 - t0).total_seconds() / 60, 1),
        "rpo_seconds_at_start": round((t0 - latest).total_seconds()),
        "restored_endpoint": restored["Endpoint"]["Address"],
        "engine": restored["EngineVersion"],
    }
    rds.delete_db_instance(
        DBInstanceIdentifier=target, SkipFinalSnapshot=True, DeleteAutomatedBackups=True
    )
    print("deleting the restored copy …", flush=True)
    rds.get_waiter("db_instance_deleted").wait(
        DBInstanceIdentifier=target, WaiterConfig={"Delay": 30, "MaxAttempts": 60}
    )
    result["deleted_at"] = datetime.now(UTC).isoformat()
    out = ROOT / "docs" / "progress" / "day-11" / "restore-drill.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
