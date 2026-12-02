# Day 11 Task 4 — Cost report

- **Source:** AWS Cost Explorer, **unblended cost before credits** (`RECORD_TYPE` ≠ Credit/Refund),
  read 2 Dec 2026. Cost Explorer lags about 24 h, so 1 Dec is incomplete.
- **Account:** Free plan, about $140 credit. Credits so far: −$48.17 (Nov) and −$2.64 (Dec):
  **nothing paid out of pocket.**

## Totals

| Period | Cost before credits |
| --- | --- |
| **November 2026** (19–30 Nov) | **$48.17** |
| December so far (1 Dec, incomplete) | $2.64 |
| **Project total so far** | **≈ $50.8** |

**Budget:** the plan's target was under $50, with alerts at $15 / $30 / $45; all three fired.
The overrun comes from running dev around the clock on 23–26 Nov ($8.5–9.7 a day) and the
30 Nov demo window being left up about 4 h while idle. From here on everything is off except
per-use services, the dev WAF ACL (≈ $0.88/day, removed at the final teardown) and AWS Config
(≈ $0.02/day).

## By service (1 Nov – 2 Dec)

| Service | $ | Why |
| --- | --- | --- |
| EKS (control plane) | 9.32 | $0.10/h per cluster while up |
| EC2 compute | 8.73 | t3.medium nodes, Karpenter app nodes, Spot k6 nodes |
| WAF | 7.90 | Web ACL + rules + Bot Control (monthly, prorated) + about 6M requests in load tests |
| EC2 – Other | 7.27 | NAT gateways ($0.056/h each), public IPv4, EBS |
| RDS | 2.42 | db.t4g.micro (dev single-AZ, demo Multi-AZ) |
| Elastic Load Balancing | 2.41 | Internal ALB |
| CloudWatch | 1.96 | Logs, Container Insights (demo), alarms |
| ElastiCache | 1.94 | cache.t4g.micro |
| API Gateway | 1.83 | Waiting-room HTTP API (load tests) |
| Kinesis | 1.67 | sale-events (1 shard dev, on-demand demo) |
| AWS Config | 1.41 | Recorder (27 types) |
| Secrets Manager | 1.14 | About 14 secrets |
| DynamoDB | 0.83 | Queue table (on-demand) |
| VPC | 0.60 | Public IPv4 addresses |
| SES | 0.38 | Ticket emails (simulator in demo) |

## By day (last 8 days)

| Day | $ | What ran |
| --- | --- | --- |
| 25 Nov | 9.70 | Dev up all day: canaries, k6 20 rps, security services |
| 26 Nov | 8.50 | Dev up |
| 27–29 Nov | 1.13 / 0.96 / 0.96 | Everything hourly down (dev WAF ACL, Config, secrets) |
| **30 Nov** | **12.09** | **Demo window 1** (10k + 50k runs), 19:39 → 03:00 UTC, about 4 h of it idle |
| **1 Dec** | 2.64 so far | **Demo window 2** (booking re-test + FIS + restore drill), 17:44 → 19:55 UTC; final figure tomorrow |

## Per demo window and per sale event

`Env` isn't an activated cost-allocation tag yet, so demo cost is taken from the daily totals
minus the about-$1/day baseline.

| Window | Cost (≈) | Sale events run | **Cost per sale event** |
| --- | --- | --- | --- |
| 30 Nov (10k + 50k, ~7 h up incl. ~4 h idle) | ≈ $11 | 2 | **≈ $5.5** (≈ $2.5 without the idle hours) |
| 1 Dec (3 × 10k incl. the AZ drill, 2.2 h) | ≈ $4 (estimate; 1 Dec incomplete) | 3 | **≈ $1.3** |

**Rule of thumb:**
- a demo window costs about **$0.6/h** for its hourly parts;
- a 10k sale adds about **$0.5**: WAF requests, API Gateway, DynamoDB, Spot k6;
- a 50k sale adds about **$2.2**.

## make up / make down

- **dev up:** about $0.35/h: EKS $0.10, 2 × t3.medium, 1 NAT, ALB, RDS micro, Redis micro,
  Kinesis shard. `make down` leaves only per-use and monthly items.
- **demo up:** about $0.6/h: 2 NAT gateways, Multi-AZ RDS, Redis replica, Karpenter, Container
  Insights, WAF.
- Always `make down` / hourly-off at the end of a session; `make billing-check ENV=dev|demo` must
  list nothing.

## Follow-ups

- Activate `Project`, `Env`, `Component` as cost-allocation tags (free, Billing console) so
  windows can be costed exactly. Tags are already on every resource via `default_tags`.
- Final teardown: dev WAF off (≈ $0.88/day); `make security-off` before about 26 Dec.
