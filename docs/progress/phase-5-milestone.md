# Phase 5 — Harden and scale → Milestone M5

- **Checked on:** 2026-11-30 19:39 UTC → 1 Dec about 03:00 UTC (runs 20:59–22:05 UTC), demo
  environment through CloudFront (`https://d2pknb3vuu06ll.cloudfront.net`)
- **"Done when"** (plan): *the 50,000-user test report shows the SLOs met with zero oversold
  seats, and a deliberately broken release rolls back on its own.*
- **Result: PARTLY MET.**

| Condition | Result |
| --- | --- |
| 50,000-user test report | ✅ 50,000 **real** VUs (10 shards × 5,000, one per fan; not the fallback); 3.85M requests ([task-04-loadtest](day-10/task-04-loadtest.md)) |
| Zero oversold seats | ✅ 0 at 10k and 50k, 7/7 SQL checks each |
| SLO: join success ≥ 99.9% | ✅ 100% at 50k (97.0% at 10k, from the test issuer's JWKS bottleneck, fixed in #80) |
| SLO: booking p95 ≤ 500 ms | ❌ 4–13 s (ALB p95) in the first 3–4 minutes of each sale, 0.05–0.1 s after. Backpressure did its job (rate 600 → 143 → back to 600) |
| Broken release rolls back on its own | ✅ Day 10 Task 2: aborted 5 min 57 s after the merge, full rollback 9 s later ([task-02-canary-rollback](day-10/task-02-canary-rollback.md)) |

**Open to close M5 fully:** the booking path under a sale-start burst. Next steps: X-Ray at 100%
for one run, then probably a short-TTL seat-map cache instead of invalidate-on-every-hold, and DB
pool waits measured. Re-run 50k with the sequencer at about 20 concurrent. Your call whether to
do it before the 2 Dec deadline (demo window about $3–4 if torn down promptly) or to report it as a known limit.

## How to demo it

1. Open the k6 results ([loadtest-11302136.json](day-10/loadtest-11302136.json)): real VUs,
   join %, p95 per stage.
2. Show the oversold check output (7 × PASS) from the report.
3. Show the backpressure table (rate dropping while p95 is high, then recovering).
4. Show the canary abort timeline from Task 2.

## Screenshots to take (next demo window or from CloudWatch now)

- CloudWatch: `surgegate-demo-queue-backpressure` logs 21:45–21:56 UTC (the rate changes).
- CloudWatch metrics: ALB TargetResponseTime p95 and RequestCount for `surgegate-demo-api`,
  21:40–22:00 UTC (kept 15 months).
- API Gateway access logs: join 202s at 21:42–21:43.
- The Day 10 Task 2 Argo Rollouts abort (already in that report).
