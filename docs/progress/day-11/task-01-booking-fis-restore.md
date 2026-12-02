# Day 11 — booking fix + re-test, AWS FIS AZ outage, RDS restore drill (one demo window)

- **Date:** 2026-12-01 (UTC), demo window 17:44 → 19:55 UTC (2.2 h)
- **Phase / milestone:** Phase 5 (M5 booking SLO) + Phase 6 Day 11 Tasks 1–2
- **Status:**
  - FIS drill: done, 0 lost orders after one webhook re-send (gap found);
  - restore drill: done, RTO 11.1 min;
  - booking latency: halved, root cause measured, **still above the SLO**.
- **PRs:**
  - [#84](https://github.com/sheshagiri-62/surgegate/pull/84): booking burst fix + FIS/restore drill code;
  - [#85](https://github.com/sheshagiri-62/surgegate/pull/85): demo values;
  - [#86](https://github.com/sheshagiri-62/surgegate/pull/86): DB pool sized to `max_connections`;
  - this PR: results, runner `--zone`, issuer pre-warm, report timezone fix.

## 1. What the task was

Your plan (1 Dec), one window:
1. fix the booking slowness (cause from the 30 Nov data);
2. demo sequencer concurrency 20;
3. demo up;
4. a 10k run (booking p95/p99, % of joins numbered, oversold check);
5. FIS: cut one AZ for 5 minutes during a k6 run (lost orders, error rate, recovery time);
6. RDS point-in-time restore drill (RTO), then delete the copy;
7. demo hourly parts off (kept).

## 2. What I did, step by step

1. **Diagnosis from the 30 Nov metrics:** database CPU ≤ 22%, read/write latency in ms, no
   Kinesis or Step Functions throttling, low pod CPU. So the time was queueing inside the pods.
2. **Fixes in #84:**
   - holds no longer drop the cached seat map (that meant one 2,000-seat rebuild per hold);
   - fresh TTL 1 s, single-flight rebuild, stale-while-revalidate, cached bytes served as is;
   - mock-pay's blocking checkout handler moved off its event loop;
   - pre-scale to 8 pods before a sale; sequencer concurrency 20;
   - a **slow-request log** (threads busy, DB connections checked out) so the run would show the
     cause;
   - the FIS module + drill scripts.
3. Demo up (two applies: keygen between them), values PR, canary under 20 req/s.
4. **Restore drill** started in parallel with the first run.
5. **Run 1 (10k)** found the real limit live: `FATAL: remaining connection slots are reserved for
   roles with privileges of the "rds_reserved" role`. db.t4g.micro `max_connections` is **79**,
   not the ~112 I had estimated, and 8 pods × (5 + 5) + workers exceeded it. #86 sized the pool:
   4 + 2 per pod, 10 s wait, ≈ 64 connections in total.
6. **Run 2 (10k) + FIS.** k6 was pinned to ap-south-1b. At 19:00:04 FIS cut **ap-south-1a** (the
   RDS primary's AZ) for 5 minutes and forced an RDS failover. Lost-order check by comparing
   mock-pay captures with paid orders.
7. **Run 3 (10k), clean,** with both fixes, to measure booking latency.
8. Teardown:
   - k6 removed;
   - **Karpenter NodePools deleted first** (no orphaned nodes this time);
   - then everything hourly off in one apply: 162 destroyed, RDS final snapshot
     `surgegate-demo-pg-final-f20ed5c6`, demo kept.

### Commands I ran

```bash
terraform -chdir=infra/envs/demo plan -var=enable_{nat_gateway,eks,data,kinesis,waf,loadtest,chaos}=true \
  -var=restore_snapshot_id=surgegate-demo-pg-final-5a4ce8eb -out=w1.tfplan && terraform … apply w1.tfplan
python tests/load/demo_loadtest.py keygen          # as soon as the issuer existed (mid-apply)
terraform … plan -out=w2.tfplan && terraform … apply w2.tfplan          # authorizer
python infra/scripts/demo_values.py tests/load/.demo-out.json         # #85
python tests/dr/restore_drill.py                                      # PITR, RTO, delete
python tests/load/demo_loadtest.py setup --fans 10000 --rate 600 && … start && … watch && … collect && … check
python tests/dr/prewarm_issuer.py 400                                 # runs 2 and 3
python tests/load/demo_loadtest.py start --zone ap-south-1b           # run 2: k6 outside the cut AZ
python tests/dr/az_drill.py start   # 19:00:04 UTC     && python tests/dr/az_drill.py report
kubectl -n mock-pay exec … POST /mockpay/test/webhooks/pay_SLGA8YPv37hhJc/resend   # the dropped webhook
kubectl delete nodepools --all                                        # before the teardown apply
terraform -chdir=infra/envs/demo plan -out=off.tfplan && terraform … apply off.tfplan
```

## 3. Results

**Booking (10k runs, 2,000 seats, arrivals over 60 s, 10,000 real VUs each):**

| | Run 1: cache fix | Run 3: cache + pool fix | SLO |
| --- | --- | --- | --- |
| Joins succeeded | 96.6% (337 test-issuer JWKS 401s) | **100%** (issuer pre-warmed) | 99.9% ✅ |
| Joins that got a queue number | **100%** (9,663 / 9,663) | 100% | |
| Seat map p95 / p99 | 4.8 / 15.5 s | 3.9 / 5.9 s | |
| Hold p95 / p99 | 15.0 / 19.5 s | **7.8 / 9.1 s** | 0.5 s ❌ |
| Order p95 / p99 | 17.4 / 22.2 s | 10.4 / 12.2 s | |
| 5xx seen by k6 | 157 | **2** | |
| Oversold (7 SQL checks) | **0** | **0** | 0 ✅ |

**Why still slow, measured** (run 3, 3,602 slow-request lines): during the burst every pod had
**all 6 DB connections checked out** and **34–40 of 40 request threads busy**. Holds median
3.5 s, seat map 2.3 s, orders 4.7 s, even `/healthz` 1.3 s. Requests queue for database
connections. The total is capped by `max_connections` = 79, while database CPU stays low, because
a request holds its connection from its first query to the response ("idle in transaction": 17
seen). **Next fix:**
- RDS Proxy, or db.t4g.small (about 180 connections, +$0.03/h);
- release the connection before external calls (Step Functions, Kinesis, mock-pay).

Not done in this window.

**AZ outage (FIS `EXPVNqgNApKxiQpZLE`, 19:00:04 → 19:05:49, ap-south-1a cut + RDS failover → 1b):**

| | Result |
| --- | --- |
| Lost orders (captured payment, order not paid) | **1 → 0**. The webhook for order `361f6efa…` went out once at 19:06:17 (`attempt 1 → 502`, right after the cut, while targets were re-registering), with **no retry**. Recovered by re-sending it (what Razorpay's own retries would do) |
| Booking error rate during the cut (ALB 5xx / requests) | **38.9%** (1,139 / 2,926) |
| Booking p95 during the cut | 19–30 s |
| Recovery time | **About 2 minutes** after the cut ended: 19:07 p95 1.5 s, from 19:08 0.03–0.06 s, 0 errors |
| RDS failover | primary 1a → 1b during the drill |
| Oversold | **0** (7/7) |
| Joins | 100% (k6 in 1b) |

**Gap:** a webhook lost in a short outage stays lost. The mock sends once, and the booking API has
no reconciliation. Fix: retries in mock-pay like Razorpay's, plus a reconciliation job that asks
the provider about pending orders older than 2 minutes. To do.

**Restore drill:** `surgegate-demo-pg-restore-12011815`, latest restorable time 18:11:11:

| | Result |
| --- | --- |
| **RTO** (restore call → `available`) | **11.1 minutes** (18:15:20 → 18:26:28) |
| RPO at start (age of the latest restorable time) | 249 s (about 4 min; continuous backups) |
| Copy deleted | 18:28:00 (no final snapshot, automated backups deleted) |

## 4. Errors I hit and how I fixed them

| # | Error (exact message) | Cause | Fix |
| --- | --- | --- | --- |
| 1 | `FATAL: remaining connection slots are reserved for roles with privileges of the "rds_reserved" role` | db.t4g.micro `max_connections` = 79; 8 × (5+5) + workers > 73 usable | #86: 4+2 per pod, 10 s wait (≈ 64 total) |
| 2 | `BadRequestException … No public key has been found with this issuer` (authorizer update, first apply) | Keygen finished seconds after the authorizer step | Second apply (runbook); keygen started mid-apply |
| 3 | CI: `test_hold_two_seats` expected `held` right after a hold | By design the map may now be up to 1 s old | Test helper clears the cached copy |
| 4 | CI: `StopIteration` in the slow-log test | App logging bypasses `caplog` | Capture the logger call |
| 5 | 337 joins `401 JWKS communication error` (run 1) despite the SSM fix | Cold issuer Lambdas at the join burst (test issuer only) | Pre-warm 400 instances before arrivals (runs 2, 3: 100%) |
| 6 | Watch crashed: `EndpointConnectionError … rds.ap-south-1.amazonaws.com` | It exec'd into a pod in the cut AZ | Restarted after the cut |
| 7 | Drill report: `requests_during_cut: 1` | boto3 returns CloudWatch timestamps in local time (IST); I matched UTC minutes | `astimezone(UTC)` |
| 8 | Lost order (webhook `→ 502`, one attempt) | No webhook retry, no reconciliation | Re-sent; retry + reconciliation to do |
| 9 | Docker not running locally (`dockerDesktopLinuxEngine` not found) | No local Postgres/Redis for a full benchmark | In-process benchmark: seat-map encoding 9 ms, not the cause |

## 5. How I verified it works

- Oversold SQL check after each of the 3 runs: 7/7 PASS.
- FIS: experiment `completed`, RDS primary moved to 1b, per-minute ALB metrics in
  `az-drill-12011851.json`.
- Restore: instance `available`, then deleted (waiter).
- After teardown (19:57 UTC):
  - `make billing-check` for demo and dev: nothing billable by the hour;
  - demo `terraform plan`: "No changes";
  - teardown apply: 0 added, 12 changed, 162 destroyed, no ordering errors (NodePools deleted
    first; WAF ACL and VPC origin created with `create_before_destroy`).

## 6. Cost impact

Window 17:44 → 19:55 UTC (2.2 h) at about $0.6/h ≈ $1.3, plus:
- WAF requests (about 2.3M) $1.4;
- FIS about $0.6;
- Spot k6 about $0.2;
- restore copy $0.01;
- API Gateway, DynamoDB, NAT data about $0.4.

**About $4**, as estimated. Cost Explorer will confirm in about 24 h.

## 7. Security Hub items you checked (1 Dec)

- **IAM user `shruthana`:** created 22 Jul 2026 (before the project); never signed in, no access
  keys. You assigned MFA (console access enabled with MFA); no other change. Clears IAM.5 at the
  next check; IAM.8 (unused credentials) and IAM.2 (policies attached to users) remain.
- **Bucket `multi-region1-content-ap`** (ap-south-1, created 22 Jul 2026, before the project):
  - **public access blocked**: all 4 bucket-level Block Public Access settings on, no bucket
    policy;
  - findings PASSED: S3.2, S3.3, S3.6, S3.8, S3.12;
  - findings FAILED: S3.5 (no TLS-only policy, MEDIUM), S3.9 (no access logging, MEDIUM), S3.13
    (no lifecycle, LOW).

  Left as is, at your request. Separately, the **account-level** Block Public Access isn't set
  (S3.1), one of the 5 free quick fixes.

## 8. Interview notes

- **Q:** Your booking API was slow but the database was idle. Why?
  **A:** Connections, not CPU. A t4g.micro allows 79, each pod's pool can hold only a few, and a
  request keeps its connection for its whole duration. Under a burst every pod had all its
  connections out and its 40 request threads waiting. Fixes, in order: right-size the pool to the
  limit (halved the latency), then RDS Proxy or a bigger instance, and release connections before
  external calls.
- **Q:** What happened when you cut an availability zone?
  **A:** For 5 minutes about 39% of booking requests failed while the database failed over.
  2 minutes after the cut the service was healthy again. No seat was sold twice, and the one
  payment whose webhook was dropped was recovered. That showed we need webhook retries plus
  reconciliation, not just Multi-AZ.
- **Q:** What's your RTO for the database?
  **A:** A point-in-time restore to a new instance took 11 minutes, and the restore point was
  about 4 minutes old.

## 9. Next task

Booking capacity (RDS Proxy or a larger instance + early connection release); webhook retries +
reconciliation; Day 11 cost report; Day 12 README and video.
