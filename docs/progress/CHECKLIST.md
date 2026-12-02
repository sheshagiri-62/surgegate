# SurgeGate — Build checklist

Source: [implementation plan](../implementation-plan.md). One plan-day per calendar day,
Thu 19 Nov → Mon 30 Nov 2026. 1–3 Dec is overflow buffer only.
Tick a box only when the task report exists in `docs/progress/day-XX/`.

## Setup (first 4 hours of Day 1)

**Accounts**

- [x] AWS account plan checked: **Free plan**, $140 credit, ends 22 Jan 2027; region `ap-south-1`
- [x] Free-plan service check (read-only, 19 Nov): EKS and WAF reachable; MSK and Kinesis blocked (`SubscriptionRequiredException`)
- [x] Decision: sale-events stream = EventBridge + Kinesis, not MSK ([ADR 002](../adr/002-eventbridge-kinesis-instead-of-msk.md))
- [x] Paid plan confirmed (`accountPlanType: PAID`, 19 Nov; $140 credit kept)
- [x] Kinesis reachable after the upgrade (used since Day 8: sale-events stream)
- [x] EC2 vCPU quota in ap-south-1: 16 (21 Nov), then **32 On-Demand + 32 Spot** (25 Nov, for the demo load tests)
- [ ] Root user: MFA on, no access keys, never used again
- [x] IAM user `sheshagiri-admin`; CLI login with `aws login --profile surgegate` (verified with `sts get-caller-identity`)
- [ ] IAM user MFA confirmed
- [x] AWS Budgets: alerts at $15, $30 and $45 to email (`surgegate-monthly`, in Terraform since Day 9, usage before credits)
- [ ] Azure for Students account (PES email)
- [x] GitHub repository `surgegate` (public)
- [x] Branch protection on `main` (required check `infra-plan`, 0 approvals)
- [ ] Razorpay account in test mode; test key ID and secret noted (not in Git)
- [ ] Demo domain, managed in Route 53

**Tools**

- [x] Terraform, AWS CLI v2, kubectl, Helm, Docker, Python 3.12, Node.js LTS, k6
- [ ] Argo CD CLI
- [x] pre-commit, tflint, ruff, GNU make (installed in Day 1 Task 1)

**Habits**

- [x] Provider `default_tags`: `Project=surgegate`, `Env`, `Component`
- [ ] `make down` at the end of every session

## Phase 1 — Foundations (Days 1–2) → M1

**Day 1 — Thu 19 Nov**

- [x] 1. Create the repo structure, Makefile, pre-commit hooks and a README stub
- [x] 2. `infra/bootstrap`: S3 state bucket with versioning and native lock file; GitHub OIDC provider; `plan` (read-only) and `apply` roles
- [x] 3. `infra-plan.yml`: on every pull request, run `terraform fmt`, `validate`, `tflint` and post the plan as a comment
- [x] 4. `network` module: VPC, two AZs, public/private/data subnets, one NAT, S3 and DynamoDB gateway endpoints
- [x] 5. ADR 001: why EKS, SQS for jobs + EventBridge/Kinesis for events, static buyer site

**Day 2 — Fri 20 Nov**

- [x] 1. `eks` module: cluster, managed node group, Pod Identity, AWS Load Balancer Controller
- [x] 2. Install Argo CD on the cluster; point it at `deploy/argocd`
- [x] 3. ECR repository; `build-deploy.yml` builds a hello-world FastAPI image, scans it, pushes it, bumps the Helm tag
- [x] 4. `edge` module (first part): Route 53 zone, ACM certificate, ALB ingress for `api.<domain>` — **paused**: ALB side done; CloudFront blocked until account verification (ADR 003) — **CloudFront live 23 Nov**
- [x] 5. `make up` / `make down` working for dev

- [x] **M1:** a merge to `main` deploys hello-world to EKS through Argo CD, it answers at `https://api.<domain>/healthz`, and `make down` leaves nothing billable — met 23 Nov with the CloudFront default domain ([phase-1-milestone](phase-1-milestone.md))

## Phase 2 — Booking core (Days 3–4) → M2

**Day 3 — Sat 21 Nov**

- [x] 1. `data` module: RDS PostgreSQL (single-AZ in dev), ElastiCache Redis, S3 buckets, KMS key, Secrets Manager entries (snapshot-restore check pending next `make up`)
- [x] 2. Booking API: SQLAlchemy models and Alembic migrations for tenants, events, seats, holds, orders, order_items
- [x] 3. Cognito user pool with buyer and organiser groups; JWT checks in FastAPI
- [x] 4. Organiser endpoints: create event, upload seat map (CSV), list events — tenant-scoped

**Day 4 — Sun 22 Nov**

- [x] 1. Seat map endpoint with Redis cache and invalidation on change
- [x] 2. Hold endpoint: single conditional `UPDATE`, per-buyer limit in the same transaction
- [x] 3. Concurrency test: 200 parallel requests for the same 10 seats; exactly 10 holds succeed
- [x] 4. Cross-tenant test: organiser A can never read or change organiser B's events
- [x] 5. Buyer Next.js app: event page and seat picker calling the API (no queue yet)

- [x] **M2:** an organiser creates an event with a seat map, a buyer holds seats from the browser, and the concurrency test proves zero double bookings ([phase-2-milestone](phase-2-milestone.md); browser click-through = your demo step)

## Phase 3 — Waiting room (Days 5–6) → M3

**Day 5 — Mon 23 Nov**

- [x] 1. `queue` module: API Gateway, `join` Lambda writing to SQS, `sequencer` Lambda assigning positions in batches into DynamoDB
- [x] 2. One place per account (conditional write); pre-queue shuffle at sale start
- [x] 3. `position` endpoint returning a signed queue token (key in Secrets Manager)
- [x] 4. `serving` endpoint behind CloudFront with a 5-second cache — API Gateway done; **5 s CloudFront cache pending CloudFront verification**

**Day 6 — Tue 24 Nov**

- [x] 1. `valve` Lambda on EventBridge Scheduler raising "serving N" by the admission rate; pause and resume
- [x] 2. `admit` endpoint issuing a 15-minute booking pass; CloudFront Function checking it on `/book/*` — booking API checks the pass; **CloudFront Function check pending CloudFront verification**
- [x] 3. Buyer waiting-room page: countdown, position, estimated wait, automatic redirect when admitted
- [x] 4. k6 script: 1,000 virtual users join, wait and get admitted — run: 977/1,000 joined (Lambda concurrency 10), all 977 admitted; re-run after quota increase

- [x] **M3:** 1,000 simulated buyers join, the pre-queue is shuffled, they are admitted at the set rate, and `/book/*` without a valid pass is refused at the edge — **met 23 Nov** ([phase-3-milestone](phase-3-milestone.md)): 1,000/1,000 joined + admitted at 250/min, shuffled; /book/* refused at the edge

## Phase 4 — Checkout and live events (Days 7–8) → M4

**Day 7 — Wed 25 Nov**

- [x] 1. Step Functions hold timer: wait 10 minutes, release only if still held by the same hold ([task-02-hold-timer](day-07/task-02-hold-timer.md); live: released after the wait, `hold_released` on the bus)
- [x] 2. Orders with idempotency keys; Razorpay test-mode checkout in the buyer app — **mock provider per [ADR 004](../adr/004-mock-payment-provider.md)** ([task-03-orders-checkout](day-07/task-03-orders-checkout.md); live via CloudFront: same key = same order, pay → redirect, webhook sent)
- [x] 3. Webhook endpoint: verify signature, put on SQS; order worker confirms exactly once by payment ID ([task-04-payments-webhook](day-07/task-04-payments-webhook.md); live: duplicate = no change, bad signature = 400, DLQ alarm demo)
- [x] 4. Late-payment rule: re-hold if seats are free, otherwise refund (test mode) and notify ([task-04-payments-webhook](day-07/task-04-payments-webhook.md); live: free = paid, resold = refunded + `payment_refunded`)

**Day 8 — Thu 26 Nov**

- [x] 1. Ticket worker: PDF + QR code to S3, email through SES (verified sandbox addresses) ([task-01-ticket-worker](day-08/task-01-ticket-worker.md); live: 3.3 s to email, replay = no second email, 39 redriven copies → 3 emails)
- [x] 2. `events` module: EventBridge bus + Kinesis stream `sale-events`; producers in the queue Lambdas and the booking API — **done early on Day 7** (Pipe stream → bus; consumers still Day 8)
- [ ] 3. Consumers: live-dashboard (WebSocket push), analytics (S3 + Athena table), audit — **live-dashboard ([task-03a](day-08/task-03a-live-dashboard.md)) and analytics ([task-03b](day-08/task-03b-analytics.md)) done; audit → **future work** (1 Dec decision)**
- [x] 4. Organiser SSR dashboard on EKS: live numbers, pause/resume, admission rate, attendee export; gate check-in endpoint ([task-04-organiser-dashboard](day-08/task-04-organiser-dashboard.md); live via CloudFront: one-time check-in, CSV with stored email + formula escaping, relative redirects)

- [x] 5. (added, your request) Buyer site on S3 behind the same CloudFront: `/queue/` page renamed to `/waiting/`, rewrite function, explicit ALB behaviours, allow-lists, CI deploy role ([task-05-buyer-site-s3](day-08/task-05-buyer-site-s3.md); M3 edge check re-run: all pass)

- [x] **M4:** a buyer goes from queue to paid ticket email in one run, a duplicate webhook changes nothing, an unpaid hold is released after 10 minutes, and the organiser watches it update live ([phase-4-milestone](phase-4-milestone.md); met 25 Nov in one run; event → dashboard 0.3–3.7 s; re-take your recording on the M4 page)

## Phase 5 — Harden and scale (Days 9–10) → M5

**Day 9 — Fri 27 Nov**

- [x] 1. Build the `demo` environment: two NAT gateways, Multi-AZ RDS, Redis replica, Karpenter, 2+ nodes — code + plan ([task-01-demo-env](day-09/task-01-demo-env.md)); **applied 30 Nov for the load tests** ([task-04-loadtest](day-10/task-04-loadtest.md)); hourly parts off again, demo kept
- [x] 2. WAF on CloudFront and API Gateway: rate rules, managed bot rules on `/queue/*`, challenge before join ([task-02-waf](day-09/task-02-waf.md); burst → 429, curl join → challenged, webhooks never; queue Lambdas refuse requests not through CloudFront; your Chrome join check open)
  - **Must exclude `/webhooks/*`** from rate/bot/challenge rules (server-to-server payment webhooks; auth = HMAC signature). See [task-03-orders-checkout](day-07/task-03-orders-checkout.md).
- [x] 3. Observability: structured logs, CloudWatch "sale room" dashboards, Container Insights, X-Ray through OpenTelemetry ([task-03-observability](day-09/task-03-observability.md); traces confirmed in X-Ray; Container Insights metrics in demo only, ~$0.60/day)
- [x] 4. SLO alarms; SNS email alerts; three runbooks (queue backlog, booking latency, payment backlog) ([task-04-slo-alarms](day-09/task-04-slo-alarms.md); 14 alarms, forced ALARM → email OK; budget now counts usage before credits)

**Day 10 — Sat 28 Nov**

- [x] 1. Pre-scaling job 15 minutes before a sale; backpressure Lambda lowering the admission rate when p95 > 500 ms ([task-01-prescale-backpressure](day-10/task-01-prescale-backpressure.md); live: 3rd pod ready 9 min before a sale; rate 250 → 175 → 122 when slow, back to 250 after)
- [x] 2. Argo Rollouts canary for the booking API with automatic rollback on error rate ([task-02-canary-rollback](day-10/task-02-canary-rollback.md); broken release aborted 5 min 57 s after merge, rolled back 9 s later, 10.3% failed while live; graceful-shutdown fix: 0 errors in 2 restarts)
- [x] 3. Security: GuardDuty, Security Hub, CloudTrail; ECR scan and Trivy gates; secrets rotation check ([task-03-security](day-10/task-03-security.md); trials to ~26 Dec, Config 27 types; follow-up: Config $0.02/day, FSBP 73%, 5 free quick fixes open ([SUMMARY](day-10/SUMMARY.md)); secrets: RDS master rotates every 7 days; 3 of 4 signing-key verifiers are single-key, so rotation needs multi-key support first, see report)
- [x] 4. k6 runs at 10,000 then 50,000 virtual users; record join success, booking p95, oversold seats, cost ([task-04-loadtest](day-10/task-04-loadtest.md); 50,000 real VUs, joins 100%, **0 oversold** both runs, booking p95 4–13 s for the first minutes ❌, backpressure 600 → 143 → 600, window ≈ $9–10 incl. ~4 h idle)
  - **WAF (Day 9):** run k6 against the **CloudFront URL** (`QUEUE_API=https://<distribution>`; `execute-api` answers 403) with the load-generator ALLOW rule on: `-var=enable_waf=true -var=waf_load_test_enabled=true -var='waf_load_test_cidrs=["<generator IP>/32"]'`, and switch it off right after the run.
  - **Kinesis at 50k users (note from Day 8):** one provisioned shard takes 1,000 records/s (1 MB/s) for writes, so it will throttle (`ProvisionedThroughputExceededException`). For the demo environment, use **on-demand** mode or enough shards (`shard_count` in `infra/envs/demo`), and producers must handle throttling: retry with backoff in the background and never block or fail the request path (today's producers are best-effort and log on failure).
- [x] 5. Base image upgrade for booking-api (clear the 3 HIGH ECR findings) and a build-deploy gate that fails on HIGH ([task-03-security](day-10/task-03-security.md); Alpine: 0 HIGH/CRITICAL, p95 +15%, CPU +6%; gate = fixable HIGH/CRITICAL + ECR scan, exceptions with expiry)

- [ ] **M5:** the 50,000-user test report shows the SLOs met with zero oversold seats, and a deliberately broken release rolls back on its own — **partly met** ([phase-5-milestone](phase-5-milestone.md)): 50k + 0 oversold + rollback ✅, join SLO ✅, booking p95 SLO ❌ (open, your call)

## Phase 6 — Prove and present (Days 11–12) → M6

**Day 11 — Sun 29 Nov**

- [x] 1. AWS FIS experiment: cut one AZ's subnets for 5 minutes during a k6 run; record lost orders (target 0) ([day-11 report](day-11/task-01-booking-fis-restore.md); ap-south-1a + RDS failover, 38.9% booking errors during the cut, healthy 2 min after, 0 oversold, **lost 1 → 0** after one webhook re-send; webhook retry + reconciliation to do)
- [x] 2. Restore drill: point-in-time restore of RDS to a new instance; record the time as RTO (**RTO 11.1 min**, RPO about 4 min; copy deleted)
- [ ] 3. Azure: Static Web Apps status page; nightly backup copy to Blob Storage via GitHub Actions federated login — **future work** (1 Dec decision; README will say so)
- [x] 4. Cost report: total spend, cost per sale event from tags and Cost Explorer ([cost-report](day-11/cost-report.md); Nov $48.17 before credits, project ≈ $50.8, $1.3–5.5 per sale event; Env tag not yet activated for cost allocation)
- [ ] 5. (added) UI polish:
  - organiser events list **newest first** (Valve test was on top during M4)
  - buyer `/waiting/` **redirects to sign-in** when signed out
  - buyer header with the **signed-in user + Sign out**
  - then record the M4 demo video (after this polish, your call)

**Day 12 — Mon 30 Nov**

- [ ] 1. README with architecture, results table, how to run, cost warning
- [ ] 2. Portfolio write-up and a 5-minute demo video (queue, sale, AZ failure, rollback)
- [ ] 3. Resume bullets with measured numbers; LinkedIn post
- [ ] 4. `make down` on demo; confirm the bill has stopped

- [ ] **Before ~26 Dec 2026 (free trials end): `make security-off`** — removes GuardDuty, Security Hub and the AWS Config recorder (CloudTrail stays, free). Added 25 Nov (Day 10 Task 3); also part of the final teardown.

- [ ] **M6:** the demo video, results and write-up are public and the AWS bill is back to near zero
