# SurgeGate

**A flash-sale ticketing platform on AWS that stays up when 50,000 fans hit "Buy" at the same
second, lets them in fairly, and never sells the same seat twice.**

> **Cost warning:** `make up` creates AWS resources that bill by the hour (EKS, NAT gateways,
> ALB, RDS, ElastiCache, Kinesis). Always run `make down`, then `make billing-check`.
> See [Cost](#cost).

## The problem

Big ticket drops break ticketing sites in the same three ways:
- **the site falls over** when everyone arrives at once (Indian fans saw this with BookMyShow's
  Coldplay sale in 2024);
- **seats are double-sold** when two buyers race for the last seats;
- **bots grab the inventory**.

**SurgeGate** answers each of those:
- a **fair virtual waiting room** absorbs the crowd (everyone who arrives before the sale start
  is shuffled, then admitted in order);
- an **admission valve** lets in only as many buyers per minute as booking can serve, and backs
  off by itself when booking slows;
- booking **holds seats for 10 minutes with a conditional database update**, so a seat can't be
  sold twice;
- payments are confirmed **exactly once** from signed webhooks, with retries and reconciliation;
- tickets are emailed as a **PDF with signed QR codes** that scan **once** at the gate;
- WAF rate limits, Bot Control and challenges keep bots out of the queue.

Everything is in Terraform, deployed by GitHub Actions (OIDC) and Argo CD (canary with automatic
rollback), and was load-tested with **50,000 real virtual users** and an **AZ-outage drill**.

---

## Architecture

```mermaid
flowchart LR
  B[Buyer browser] --> CF[CloudFront + WAF<br/>Functions + KeyValueStore]
  CF -->|static site| S3[(S3 buyer site)]
  CF -->|/queue/*| APIGW[API Gateway HTTP API<br/>JWT authorizer: Cognito]
  APIGW --> LQ[Lambda: join / position / admit / serving]
  LQ --> SQS[[SQS joins + DLQ]] --> SEQ[Lambda sequencer]
  LQ & SEQ --> DDB[(DynamoDB queue table)]
  SCH[EventBridge Scheduler<br/>valve + starter + backpressure] --> DDB
  CF -->|/book/* booking pass at the edge| ALB[Internal ALB via VPC origin]
  ALB --> API[Booking API on EKS<br/>FastAPI pods, Karpenter, Argo Rollouts]
  API --> RDS[(RDS PostgreSQL Multi-AZ)]
  API --> REDIS[(ElastiCache Redis<br/>seat-map cache)]
  API --> SFN[Step Functions<br/>10-min hold timer]
  API --> MP[Mock payment provider<br/>Razorpay-shaped]
  MP -->|signed webhook| CF
  API -->|webhook| PQ[[SQS payments + DLQ]] --> OW[Order worker<br/>exactly-once]
  OW --> RDS
  OW --> TQ[[SQS tickets + DLQ]] --> TW[Lambda ticket worker<br/>PDF + QR] --> SES[SES] & S3T[(S3 tickets, KMS)]
  API & LQ & OW --> KIN[Kinesis sale-events] --> PIPE[EventBridge Pipe] --> BUS[EventBridge bus + archive]
  KIN --> LIVE[Lambda: live dashboard] --> WS[API Gateway WebSocket] --> ORG[Organiser dashboard<br/>Next.js SSR on EKS]
  KIN --> AN[Lambda: analytics] --> S3A[(S3 + Glue + Athena)]
```

**One buyer, end to end:**
1. **Join:** the buyer page calls `POST /queue/{event}/join` through CloudFront and WAF (Bot
   Control and a challenge on join). API Gateway checks the Cognito token, and a Lambda puts the
   join on SQS.
2. **Position:** the sequencer gives every place a number (pre-sale arrivals are shuffled at the
   sale start). The page polls `/serving`, cached 5 s at the edge, then `/position`.
3. **Admit:** an EventBridge Scheduler "valve" raises `serving_up_to` by the admission rate every
   minute. When the buyer's number is reached, `POST /admit` returns a **15-minute booking pass**
   (HMAC).
4. **Hold:** `/book/*` requests carry the pass, which a CloudFront Function checks at the edge
   (KeyValueStore key). The booking API holds the seats with one conditional `UPDATE … WHERE
   status = 'available'` and starts a **10-minute Step Functions timer**.
5. **Pay:** `POST /orders` (Idempotency-Key) creates the provider order; the buyer pays on the
   checkout page.
6. **Webhook:** the provider sends a signed `payment.captured`. The booking API checks the HMAC
   and queues it, and the order worker confirms it **exactly once**: late payments are re-held or
   refunded. Pending orders are also **reconciled** with the provider every 2 minutes.
7. **Ticket email:** the ticket worker renders a PDF with one signed QR per seat, stores it in S3
   (KMS) and emails it with SES.
8. **Gate check-in:** the organiser scans the QR. The signature and event are verified and the
   seat is marked used **once**; a second scan is refused.

Every step emits a sale event to Kinesis: the organiser's live dashboard (WebSocket), the
analytics tables (Athena) and the EventBridge archive (replay).

---

## Tech stack

| What | Where used | Why chosen (alternative rejected) |
| --- | --- | --- |
| **CloudFront** | `infra/modules/edge` | One HTTPS entry for the site, queue API and booking API; edge cache for `/serving` (5 s). Over a public ALB + ACM: no domain needed ([ADR 003](docs/adr/003-cloudfront-default-domain-in-front-of-alb.md)) |
| **CloudFront VPC origins** | `edge/main.tf` (`aws_cloudfront_vpc_origin`) | The ALB stays **internal**; CloudFront reaches it over AWS's network. Over a public ALB + a secret header only |
| **CloudFront Functions + KeyValueStore** | `edge/functions/booking_pass.js`, `site_rewrite.js` | Refuse `/book/*` without a valid booking pass before it reaches the cluster (sub-ms, cheap). Over Lambda@Edge: slower, pricier, and the check is pure HMAC |
| **AWS WAF** | `infra/modules/waf` | Rate limits (429), IP reputation, Bot Control on `/queue/*`, challenge on the page + join, common rules; webhooks excluded. Over writing bot logic in the app |
| **Amazon Cognito** | `infra/modules/identity` (+ `lambda/pre_token.py`) | Buyer/organiser groups, admin-only `tenant_id`, email claim via a pre-token trigger; free for 10k MAU. Over running our own auth |
| **API Gateway HTTP API** | `infra/modules/queue` | JWT authorizer before any Lambda runs, $1/M, throttling per stage. Over REST API (pricier) or ALB + Lambda |
| **API Gateway WebSocket** | `infra/modules/events/consumers.tf` | Push to the organiser dashboard, Lambda authorizer with a 60 s token. Over polling |
| **AWS Lambda** | `services/queue`, `services/workers`, `services/event-consumers` | The bursty waiting room scales per request and costs nothing idle. Over pods for the queue (scale-up lag at a sale start) |
| **Amazon SQS + DLQs** | `queue`, `async` modules | Absorbs the join burst (sequencer), payments and ticket jobs; partial batch failures; DLQ alarms. Over direct writes (lost under throttling) |
| **DynamoDB** | `infra/modules/data` (queue table) | Conditional writes = one place per account; on-demand handles a 50k burst. Over RDS for the queue (it would share the booking DB's limits) |
| **EventBridge: bus, Scheduler, Pipes, archive** | `events`, `queue` modules | Scheduler runs the valve, starter and backpressure every minute; a Pipe moves Kinesis → bus; archive for replay ([ADR 002](docs/adr/002-eventbridge-kinesis-instead-of-msk.md)) |
| **Kinesis Data Streams** | `infra/modules/events` | Ordered sale events per event id, several consumers; on-demand in demo. Over MSK (cost, ops, Free-plan block) |
| **Step Functions** | `infra/modules/async` | A 10-minute timer per hold that survives pod restarts. Over a cron sweep (coarse) or in-memory timers (lost) |
| **Amazon EKS** | `infra/modules/eks` | The booking API, order worker, organiser app and mock-pay as long-running services, deployed with GitOps ([ADR 001](docs/adr/001-eks-sqs-eventbridge-kinesis-static-buyer-site.md)) |
| **Karpenter** | `eks/karpenter.tf`, `charts/karpenter-nodes` | Burst nodes; a tainted Spot-only pool for the k6 load generators. Over Cluster Autoscaler (slower, node groups only) |
| **ALB + Load Balancer Controller** | `edge` module, `eks` module | TargetGroupBinding: Terraform owns the ALB, the controller registers pods; readiness gate. Over Ingress-created ALBs (outside Terraform) |
| **RDS PostgreSQL (Multi-AZ, PITR)** | `infra/modules/data` | Seats, holds, orders: row locks + conditional UPDATE + partial unique index stop double-selling; Multi-AZ failover; 7-day PITR. Over DynamoDB for seats (multi-row transactions) |
| **ElastiCache Redis** | `infra/modules/data`, `app/cache.py` | Seat-map cache (1 s fresh, 60 s stale, single-flight). Over in-pod caches (8 pods, 8 stale copies) |
| **Amazon S3** | `data`, `edge` modules | Buyer site (OAC), ticket PDFs (KMS, presigned 5-min links), analytics. — |
| **Amazon SES** | `infra/modules/async/tickets.tf` | Ticket emails (sandbox; mailbox simulator in load tests). Over a third-party mail API |
| **AWS KMS** | `infra/modules/data` | Customer key for tickets, analytics and secrets. — |
| **Secrets Manager** | every module | Signing keys, Razorpay-shaped keys, Redis auth, RDS-managed master secret (rotates every 7 days). No secrets in Git or tfvars |
| **Amazon ECR** | `infra/envs/shared` | Images, scan on push, immutable tags, lifecycle. — |
| **CloudWatch + Container Insights** | `infra/modules/observability`, `eks/observability.tf` | Sale-room dashboard, 14 SLO alarms, pod logs/metrics (demo). — |
| **X-Ray via OpenTelemetry** | `app/telemetry.py`, `infra/envs/shared/tracing.tf` | Traces through the CloudWatch agent; Transaction Search; 1–10% sampling. Over the X-Ray SDK (vendor-specific) |
| **Amazon SNS** | `infra/modules/async` | Alarm and DLQ emails. — |
| **GuardDuty** | `infra/modules/security` | Threat detection: EKS audit logs + S3 data events (trial). — |
| **Security Hub (FSBP)** | `infra/modules/security` | One posture score; FSBP standard only. — |
| **AWS Config** | `infra/modules/security` | Only the 27 resource types FSBP needs, no snapshots (about $0.02/day). — |
| **CloudTrail** | `infra/modules/security` | Management events, log-file validation, 90-day S3 lifecycle (free first trail). — |
| **AWS FIS** | `infra/modules/chaos`, `tests/dr/az_drill.py` | AZ-outage drill: cut one AZ's subnets for 5 min + RDS failover. Over hand-made NACL changes |
| **Athena + Glue** | `infra/modules/events/analytics.tf` | SQL over gzip JSONL sale events in S3, no servers. Over Redshift (cost) |
| **Terraform** | `infra/` (14 modules, 3 envs + bootstrap) | All infrastructure; S3 state with native lock files; saved plans only. Over CloudFormation/CDK (portable, plan-first) |
| **GitHub Actions + OIDC** | `.github/workflows`, `infra/bootstrap/iam.tf` | CI, plans on every PR, image build/scan/push; no AWS keys anywhere. — |
| **Trivy** | `.github/workflows/build-deploy.yml`, `.trivyignore.yaml` | Fail the build on fixable HIGH/CRITICAL; exceptions need a reason + expiry. Plus the ECR scan gate |
| **Helm** | `deploy/helm/*` | One chart per service, dev/demo values. Over raw manifests |
| **Argo CD** | `deploy/argocd`, `deploy/argocd-demo` | GitOps app-of-apps; the CI tag bump is the deploy. Over `kubectl apply` from CI (cluster creds in CI) |
| **Argo Rollouts** | `templates/rollout.yaml`, `analysis.yaml` | Canary 25 → 50 → 100% with ALB-metric analysis; no data = failure. Over plain Deployments |
| **k6** | `tests/load/k6`, `tests/load/demo_loadtest.py` | Real VUs (1 VU = 1 fan), sharded Jobs on Spot nodes inside the cluster. Over Locust (fewer VUs per core) |
| **FastAPI** | `services/booking-api`, `services/mock-pay` | Typed Python APIs, OpenAPI for free. — |
| **SQLAlchemy 2 + Alembic** | `services/booking-api/app`, `alembic/` | Explicit SQL where it matters (holds), migrations as an Argo CD sync hook. — |
| **Next.js (TypeScript, Tailwind)** | `web/buyer` (static export → S3), `web/organiser` (SSR on EKS) | Static buyer site = no servers on the hot path; SSR organiser for the session cookie |
| **Mock payment provider** | `services/mock-pay` ([ADR 004](docs/adr/004-mock-payment-provider.md)) | Razorpay-shaped API, checkout page and signed webhooks; no merchant account needed. Over a real gateway in test mode (KYC) |

## Key design decisions

- **The waiting room is a valve, not a wall.** Admission is a rate (buyers per minute) that
  Scheduler applies every minute and a backpressure Lambda lowers when booking slows. Pre-sale
  arrivals are shuffled; later arrivals are first-come.
  ([blueprint](docs/blueprint.md), [ADR 001](docs/adr/001-eks-sqs-eventbridge-kinesis-static-buyer-site.md))
- **Holds are one conditional UPDATE.** The rows are locked in id order; a partial unique index
  on sold order items is the last line of defence. 0 oversold seats in every run, checked with
  7 SQL checks.
- **Payments are exactly once.** A webhook is an HMAC over the raw body, then SQS, then the order
  worker. There is one payment row per provider payment id; late payments are re-held or
  refunded; pending orders are reconciled with the provider.
  ([ADR 004](docs/adr/004-mock-payment-provider.md))
- **Mock payment provider:** Razorpay-shaped, so the swap to the real one is a config change
  ([ADR 004](docs/adr/004-mock-payment-provider.md)).
- **EventBridge + Kinesis instead of MSK:** cheaper, serverless, and MSK was blocked on the Free
  plan ([ADR 002](docs/adr/002-eventbridge-kinesis-instead-of-msk.md)).
- **No custom domain:** CloudFront's `*.cloudfront.net` certificate in front of an internal ALB
  ([ADR 003](docs/adr/003-cloudfront-default-domain-in-front-of-alb.md)).

---

## Results (measured)

All numbers are real measurements from the demo environment (production-shaped: 2 AZs,
Multi-AZ RDS, Redis replica) or dev, 25 Nov – 2 Dec 2026. Reports are linked.

| What | Result | Met? |
| --- | --- | --- |
| Load test, real virtual users | **50,000 real VUs** (10 shards × 5,000, 1 VU = 1 fan), 3.85M requests, 2,000 seats ([report](docs/progress/day-10/task-04-loadtest.md)) | ✅ |
| Join success (SLO 99.9%) | **100%** at 50k; 100% of joins got a queue number (sequencer at 20 parallel) | ✅ |
| Oversold seats | **0 in every run** (6 runs: 10k, 50k, 3 × 10k incl. the AZ drill, final run), 7 SQL checks each | ✅ |
| Backpressure | Booking p95 4–13 s → admission **600 → 143/min in 4 minutes**, back to 600 when p95 fell to 55 ms | ✅ |
| Booking p95 (SLO 0.5 s) | 30 Nov: hold p95 11.8 s at 50k. Cause: DB connections (db.t4g.micro **max_connections = 79**), each held for the whole request. 1 Dec, pool sized to the limit: **15.0 → 7.8 s**. Final fix (release before external calls + db.t4g.small): **see the row below** | ❌ (open) |
| Booking p95 after the final fix | *filled in after the 2 Dec run* | |
| Canary with a broken release | **Aborted 5 min 57 s after the merge, full rollback 9 s later** (10.3% of requests failed while the canary was live) ([report](docs/progress/day-10/task-02-canary-rollback.md)) | ✅ |
| Graceful shutdown | 75 ALB 5xx at scale-downs → **0 errors** over 2 full restarts (10,800 requests) | ✅ |
| Base image | Debian slim 9 HIGH → **Alpine 0 HIGH/CRITICAL**; p95 +15% (under the 20% limit) | ✅ |
| AZ outage (FIS, ap-south-1a cut 5 min + RDS failover) | **0 oversold**, booking errors **38.9%** during the cut, **healthy ~2 min after**, **0 lost orders** after one manual webhook re-send; retry + reconciliation added since ([report](docs/progress/day-11/task-01-booking-fis-restore.md)) | ✅ (with a fix) |
| RDS restore (point in time) | **RTO 11.1 min**, RPO about 4 min | ✅ |
| Ticket email | Paid → email in **3.3 s** (dev); 39 redriven duplicates → **exactly 3 emails** | ✅ |
| Event → organiser dashboard | 0.3–3.7 s | ✅ |
| WAF | Burst → 429 from request 52; plain curl join → challenged; `/webhooks/*` never challenged | ✅ |
| Security Hub FSBP | **73%** (Day 10); free fixes applied 2 Dec → *new score here* | ⚠️ |

**Not met:** the booking-latency SLO under a sale-start burst (above). The remaining FSBP
failures are paid features (Inspector, extra GuardDuty protections, Macie, VPC endpoints), listed
with reasons in the [Day 10 summary](docs/progress/day-10/SUMMARY.md).

---

## Reliability

- Multi-AZ everywhere in demo: 2 NAT gateways, Multi-AZ RDS, Redis replica, nodes in 2 AZs.
- AZ-outage drill with AWS FIS; point-in-time restore drill.
- Holds released by a timer that survives restarts (Step Functions).
- DLQs + alarms on every queue; webhook retries + reconciliation.
- Canary releases with automatic rollback; graceful shutdown + ALB readiness gate.
- Runbooks: [queue backlog](docs/runbooks/queue-backlog.md),
  [booking latency](docs/runbooks/booking-latency.md),
  [payment backlog](docs/runbooks/payment-backlog.md),
  [demo load test](docs/runbooks/demo-loadtest.md).

## Security

- **Edge:** WAF (rate limits, Bot Control, challenge, IP reputation); booking pass checked at the
  edge and in the API; the queue Lambdas refuse requests that bypass CloudFront.
- **Identity:** Cognito with groups + admin-only tenant; tenant always taken from the token.
- **Tokens:** HMAC-signed tokens for the queue, booking pass, ticket QR and live dashboard.
- **App:** CSV-injection-safe exports; return-URL allow-list (no open redirect).
- **Secrets:** Secrets Manager only; Pod Identity per service; least-privilege IAM; GitHub OIDC
  (no access keys).
- **Account:** GuardDuty, Security Hub (FSBP), Config, CloudTrail; Trivy + ECR gates on
  HIGH/CRITICAL.
- **Load-test token issuer:** demo only, buyer only, ≤ 1 h tokens, removed after every test.

## CI/CD

- **PRs:** ruff + pytest per service (with PostgreSQL/Redis/moto); lint, typecheck, Jest and
  builds for both Next.js apps; `terraform fmt`/`validate`/`plan` for every root (`infra-plan`).
- **On merge:** test → build → Trivy → push to ECR (OIDC) → ECR scan gate → CI commits the
  new image tag → Argo CD syncs → Argo Rollouts canary.
- **Infrastructure:** only from saved Terraform plans.

## Observability

- **Dashboards and alarms:** CloudWatch "sale room" dashboard; 14 SLO alarms (multi-window
  burn rate) → SNS email.
- **Logs and traces:** JSON logs with trace ids; OpenTelemetry → X-Ray (Transaction Search);
  Container Insights in demo.
- **Slow requests:** every request over 500 ms logs threads busy and DB connections in use. That
  log is how the booking bottleneck was found.

---

## Cost

- **Total so far:** **$48.17 in November + $2.64 on 1 Dec ≈ $50.8 before credits.** All of it is
  covered by the Free-plan credit, so nothing is paid out of pocket.
  ([cost report](docs/progress/day-11/cost-report.md))
- **A demo window** costs about **$0.6/h** while up. A 10k sale adds about $0.5 and a 50k sale
  about $2.2. Cost per sale event was about $1.3–5.5.
- **dev up:** about $0.35/h. `make down` leaves only per-use and monthly items.

> **Warning:** the hourly items (EKS, NAT, ALB, RDS, ElastiCache, Kinesis, WAF) keep billing
> until you switch them off. Always: `make down ENV=dev`, demo hourly-off
> ([runbook](docs/runbooks/demo-loadtest.md)), then `make billing-check ENV=dev|demo`.

## How to run

**Prerequisites:**
- AWS CLI v2 with `aws login --profile surgegate` (short-term credentials, never root);
- Terraform ≥ 1.10, kubectl, Helm 3, Python 3.12, Node 20, k6;
- on Windows, Git Bash (run `make` through `cmd //c`).

```bash
make init                    # terraform init for every root
make up ENV=dev              # EKS, NAT, ALB, RDS (restored from the last snapshot), Redis, Kinesis
make test                    # ruff + pytest for every service
make down ENV=dev            # hourly parts off; RDS final snapshot kept
make billing-check ENV=dev   # every list must be empty
```

- **Per service:** `cd services/booking-api && pytest` (PostgreSQL/Redis tests need
  `DATABASE_URL`/`REDIS_URL`); `cd web/buyer && npm test`.
- **Load test (demo, 10k/50k):** [docs/runbooks/demo-loadtest.md](docs/runbooks/demo-loadtest.md).
- **AZ drill / restore drill:** `tests/dr/az_drill.py`, `tests/dr/restore_drill.py`.

## Repo layout

```text
infra/bootstrap/        state bucket, GitHub OIDC roles, budget (one-time)
infra/modules/          14 Terraform modules: network, eks, edge, waf, identity, queue, data, async,
                        events, observability, security, chaos, loadtest_issuer, cost
infra/envs/dev|demo/    the two environments (demo = production-shaped, off between windows)
infra/envs/shared/      ECR, CloudTrail/GuardDuty/Security Hub/Config, X-Ray, Spot service role
services/booking-api/   FastAPI booking API, order worker, pre-scaler, reconcile job, Alembic
services/queue/         waiting-room Lambdas (join, sequencer, starter, valve, position, admit,
                        serving, backpressure) + the demo load-test issuer
services/workers/       hold-release + ticket worker Lambdas (PDF + QR + SES)
services/event-consumers/ live-dashboard + analytics Lambdas, WebSocket authorizer
services/mock-pay/      Razorpay-shaped mock payment provider (ADR 004)
web/buyer/              Next.js static buyer site (S3 + CloudFront)
web/organiser/          Next.js SSR organiser dashboard (EKS)
deploy/helm/            Helm charts (booking-api, mock-pay, organiser)
deploy/argocd(-demo)/   Argo CD applications for dev and demo
tests/load/             k6 scripts + demo load-test runner (10k / 50k)
tests/dr/               FIS AZ drill, RDS restore drill, issuer pre-warm
docs/                   blueprint, implementation plan, ADRs, runbooks, daily progress reports
.github/workflows/      CI, infra plans, build-scan-deploy per service
```

## Known limits and future work

- **Booking latency under a sale-start burst:** the SLO isn't met yet. Next: RDS Proxy (or a
  larger instance) after the connection-release fix.
- **Out of scope:**
  - **Azure:** status page and backup copy;
  - **UI polish;**
  - **the audit consumer;**
  - **a custom domain:** HTTPS to the origin via ACM, and DMARC for the ticket emails.
- **Security and data:**
  - multi-key verifiers for the pass / queue / live-dashboard keys, so keys can rotate;
  - the remaining paid FSBP controls;
  - activate cost-allocation tags.
- **Real Razorpay:** swap the mock (ADR 004); the webhook retries then come from Razorpay itself.

## Screenshots

> Placeholders, images to be added:

- `docs/img/waiting-room.png`: buyer waiting room (position, serving counter)
- `docs/img/seat-map.png`: seat map and hold
- `docs/img/organiser-live.png`: organiser live dashboard during a sale
- `docs/img/sale-room-dashboard.png`: CloudWatch sale-room dashboard (50k run)
- `docs/img/canary-abort.png`: Argo Rollouts aborting the broken release
- `docs/img/fis-az-drill.png`: FIS experiment + ALB 5xx / p95 during the AZ cut
- `docs/img/ticket-pdf.png`: ticket PDF with QR codes

---

Built by Sheshagiri as a portfolio project. Design, review and decisions are mine; most of the
code was implemented with an AI coding assistant (Claude Code) under that direction.
