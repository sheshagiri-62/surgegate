# SurgeGate — interview questions and answers

How to use this file: read the answer, then explain it in your own words. Every answer points at
something real in this repo (a file, a PR, a measured number), so you can back it up. The last
section is a one-page cheat sheet of the numbers to remember.

---

## 1. Project overview

**Q: Give me the 2-minute pitch.**
Flash sales break ticketing sites three ways:
- the site falls over when everyone arrives at once (BookMyShow's Coldplay sale in 2024);
- seats get double-sold;
- bots take the inventory.

SurgeGate puts a fair virtual waiting room in front of booking:
- serverless (API Gateway, Lambda, SQS, DynamoDB), so it absorbs any crowd;
- a valve admits only as many buyers per minute as booking can serve;
- booking runs on EKS with PostgreSQL; a seat is held with one conditional UPDATE, so it can't be
  sold twice;
- payments are confirmed exactly once from signed webhooks;
- tickets are PDFs with signed QR codes that scan once.

I load-tested it with 50,000 real virtual users and cut an availability zone with AWS FIS:
0 oversold seats in every run.

**Q: Walk me through the architecture.**
- **Edge:** CloudFront with WAF in front of everything. The buyer site is static on S3. `/queue/*`
  goes to an API Gateway HTTP API with a Cognito JWT authorizer.
- **Waiting room:** Lambdas put joins on SQS; a sequencer gives numbers in DynamoDB; an
  EventBridge Scheduler "valve" raises the serving counter every minute. Admitted buyers get a
  15-minute booking pass.
- **Booking:** `/book/*` goes through a CloudFront Function that checks the pass, then a VPC
  origin to an internal ALB in front of the FastAPI booking API on EKS (RDS PostgreSQL + Redis).
- **After the sale:** payments come back as signed webhooks → SQS → order worker; tickets go
  through SQS → a Lambda that emails a PDF via SES; every step is a sale event on Kinesis for the
  live dashboard and analytics.

**Q: What was the hardest bug?**
- **The symptom:** booking p95 was 4–13 s at the start of each sale while the database CPU sat
  at 20%.
- **The approach:** I added a slow-request log that records request threads busy and DB
  connections checked out. In the next run every pod had all its connections out and 34–40 of
  its 40 threads waiting.
- **The cause:** a db.t4g.micro allows only **79** connections. I had assumed about 112, so the
  pools tried to open more than Postgres allowed ("remaining connection slots are reserved").
  Each request also held its connection for its whole life, including calls to Step Functions,
  Kinesis and the payment provider.
- **The fix:** size the pool to the limit (p95 15 → 7.8 s), release the connection before every
  external call, and a bigger instance.

**Q: What would you change if you started again?**
- Budget database connections from day one: RDS Proxy plus explicit transaction scopes, not one
  session per request.
- Activate cost-allocation tags on day 1.
- Use `create_before_destroy` on anything CloudFront references: two teardowns failed on
  ordering.
- Build reconciliation with the payment path, not after an outage drill showed the gap.

---

## 2. Edge

### CloudFront

**Q: Why put CloudFront in front of everything?**
- **One HTTPS origin:** the site, queue API and booking API share it, so there's no CORS and no
  custom domain needed (the `*.cloudfront.net` certificate, ADR 003).
- **Edge cache:** `/queue/{event}/serving` is cached 5 s, so at 50k fans (about 5,000 polls/s)
  the API sees about one request per edge location every 5 s.
- **WAF:** it attaches at the edge.

**Q: How do cache behaviours work here?**
- **Ordered path patterns:** `/queue/*` → API Gateway (no cache, except `/serving` for 5 s);
  `/book/*` → ALB with the booking-pass function; `/organiser*` → ALB with cookies forwarded and
  no cache; the default → the S3 site.
- **Policies:** each behaviour has its own cache and origin-request policy, so auth headers
  reach the API and cookies reach the organiser app only.

**Q: What went wrong with CloudFront?**
- **The symptom:** `make down` failed with `CannotDeleteEntityWhileInUse` on the VPC origin.
- **The cause:** Terraform deleted the origin before updating the distribution that used it.
- **The fix:**
  - **one-off:** `state rm`, a normal apply, then one CLI delete;
  - **permanent:** `create_before_destroy` on the VPC origin (#77). Terraform reads that setting
    from state, so it only applies to objects created after the fix.

### VPC origins

**Q: What is a CloudFront VPC origin and why use it?**
- **What it is:** it lets CloudFront reach a private ALB over AWS's network.
- **Why use it:** our ALB is internal (no public IPs), so the only way in is CloudFront and WAF.
  Before that we would have needed a public ALB plus a secret header.
- **Bonus:** no ALB public IPv4 charge.

### CloudFront Functions + KeyValueStore

**Q: What runs at the edge?**
- **`booking_pass.js` on `/book/*`:** verifies the HMAC booking pass (signature, `typ`, expiry,
  event in the URL) with the key from a CloudFront KeyValueStore. Requests without a valid pass
  never reach the cluster.
- **`site_rewrite.js`:** maps `/x/` to `/x/index.html` for the static site.

**Q: Why a Function and not Lambda@Edge?**
- The check is pure HMAC: sub-millisecond, no network calls.
- Functions are cheaper and run at every edge location; Lambda@Edge would add cold starts and
  cost for no benefit.

**Q: What went wrong?**
- **The symptom:** in the first demo 10k run about 1,000 admitted fans got 403 at the seat map.
- **The cause:** the new demo KeyValueStore had no `pass-key`. It's a one-time copy from Secrets
  Manager, kept out of Terraform so the key never lands in state.
- **The fix:** I copied it (value never printed) and added the step to the runbook.

### WAF

**Q: What does the web ACL do?**
1. **ALLOW load generators** (an IP set, only during tests).
2. **ALLOW `/webhooks/*`:** server-to-server, authenticated by HMAC.
3. **IP reputation.**
4. **Rate limit:** 2,000 per 5 min per IP → 429.
5. **Join rate limit:** 30 a minute.
6. **Challenge** on the waiting page and on join.
7. **Bot Control (COMMON)** scoped to `/queue/*`.
8. **AWS common rule set**, with the body-size rule only counting.

**Proof:** a burst got 429 from request 52, a plain curl join got challenged, and webhooks were
never challenged.

**Q: What is a challenge, and what is token immunity?**
- **Challenge:** WAF answers with a silent JavaScript proof-of-work. A real browser solves it and
  gets an `aws-waf-token` cookie; a script without JS doesn't.
- **Immunity:** how long the token is accepted; I set 3,600 s so a fan in a long queue isn't
  challenged again. The buyer site calls the challenge SDK before join.

**Q: Why scope Bot Control to `/queue/*`?**
- Cost: Bot Control is $10/month plus per-request after 10M.
- The queue is where bots matter; the static site and webhooks don't need it.

**Q: What went wrong with WAF?**
- **Load tests from the laptop:** they hit the rate rule. The allow rule didn't match because the
  laptop used IPv6, then a rotating carrier-NAT IPv4. Fix: k6 runs inside the cluster and leaves
  through the NAT gateway's fixed Elastic IP, which is what the allow rule holds.
- **Removing the IP set:** it failed with `WAFAssociatedItemException`; the IP set is now
  permanent (empty when unused).
- **A demo teardown:** it hit the ACL ordering bug (#83).

---

## 3. Identity

### Cognito

**Q: How are roles and tenants modelled?**
- **Groups:** `buyer` and `organiser`, set only by an admin.
- **Tenant:** organisers carry `custom:tenant_id`, which users can't write.
- **Claims:** a pre-token-generation Lambda (V2 trigger, Essentials plan, no extra charge) puts
  `tenant_id` and `email` into the access token.
- **The rule:** the API takes the tenant only from the token, never from the URL or body. A
  cross-tenant test checks every organiser route.

**Q: Why put email in the access token?**
The order stores the buyer's email at creation, so the ticket worker doesn't need to call
Cognito for every order. That's faster, and Cognito's admin API has low rate limits.

### JWT validation

**Q: How does the booking API validate a token?**
- **Algorithm:** RS256 only, key from the pool's JWKS (cached, refetched on an unknown `kid`).
- **Checks:** `iss` must be our pool; `exp` with 60 s leeway; `token_use = access` (ID tokens
  refused); `client_id` in our list; tenant claim parsed as a UUID.
- **Test:** an HS256 token signed with the public key is rejected (algorithm confusion).

**Q: Tell me about the load-test token issuer.**
- **The problem:** 50k fans need 50k signed-in buyers, which in Cognito would be about $600 of
  monthly active users.
- **What I built:** a demo-only issuer. A Lambda URL serves just the discovery document and the
  JWKS; the private key sits in Secrets Manager, readable only by the k6 pods.
- **Guards:**
  - trusted only by the demo API Gateway (issuer swapped for the window) and the demo booking
    API (env vars set only there);
  - its own `iss`/`aud`;
  - tokens of 1 hour at most;
  - always a plain buyer, whatever the token says;
  - removed after every test.
- **What broke:** at a 10k join burst ~3% of joins failed with `JWKS communication error`: 300
  cold issuer Lambdas reading SSM. Fixes: SSM high throughput, then pre-warming 400 instances
  before arrivals (100%).

### Our own tokens

**Q: What tokens do you sign yourself?**
Four, all `base64url(payload).base64url(HMAC-SHA256)` with their own key and `typ`, plus a `kid`:
- **queue token:** a place in the queue;
- **booking pass:** 15 minutes, bound to user + event, checked at the edge and in the API;
- **ticket token:** one per seat in the QR, deterministic so a re-issue never changes the QR;
- **live token:** 60 s, for the dashboard WebSocket, which can't send headers.

**Q: Signed vs encrypted, which and why?**
- Signed (HMAC): the contents aren't secret (event id, seat label), but they must not be forged.
- Encryption would hide the payload but doesn't by itself prove who made it.
- HMAC is symmetric, fast and tiny. The only verifiers are our own services, so we don't need
  public-key signatures.

**Q: How would you rotate these keys?**
- Tokens carry `kid`, but 3 of the 4 verifiers accept only one key today.
- Rotation needs multi-key verification first: accept old + new, issue with new, retire old after
  the longest token lifetime. That's future work.
- The RDS master secret already rotates every 7 days (RDS-managed).

---

## 4. Waiting room

### API Gateway

**Q: Why an HTTP API rather than a REST API?**
- About 70% cheaper ($1/M vs $3.50/M), a built-in JWT authorizer, lower latency.
- We don't need REST API features like usage plans or request validation.
- Stage throttling: 1,000 rps (dev) / 5,000 rps (demo), under the account's 10,000 rps and 5,000
  burst.

**Q: How do you stop people calling execute-api directly?**
- CloudFront adds a secret origin-verify header (from Secrets Manager) to the queue origin.
- The Lambdas' `edge_only` decorator refuses requests without it, so WAF can't be bypassed;
  direct calls get 403.

### Lambda

**Q: Cold starts and concurrency, what did you measure?**
- **Concurrency:** the account limit is 1,000. At 50k, the position peak needed about 170.
- **Cold starts:** around 160 ms init for Python. They only hurt the test issuer (see Identity).
- **The bottleneck:** the sequencer was capped at 2 concurrent (dev's default), so at 50k
  39,000 joins waited in SQS. Raised to 20 for demo, and 100% of joins got numbered.

**Q: A Lambda that timed out?**
- **The symptom:** the starter timed out every minute at 10k and the queue stayed "shuffling" for
  3.5 minutes.
- **The cause:** it shuffled the pre-queue with one sequential DynamoDB write per place, about
  3,500 per 60 s.
- **The fix (#79):** reserve the numbers in one block, then write in parallel with the
  thread-safe client; timeout 300 s. At 50k it opened on time.

### SQS

**Q: How do you use visibility timeout, DLQs and batch failures?**
- **Visibility timeout:** 6 × the function timeout (AWS guidance).
- **DLQs:** every queue has one plus an alarm; `maxReceiveCount` 5.
- **Batch failures:** consumers return `batchItemFailures`, so one bad message doesn't retry the
  whole batch.
- **Join queue:** batches of 100 with a 1 s window.

**Q: When did a DLQ fill up?**
- **The symptom:** in the 30 Nov demo, ticket emails failed with `AccessDeniedException`; 235 jobs
  reached the DLQ.
- **The cause:** demo reused dev's SES identity and its policy listed no identity.
- **The fix:** `identity/*` for the account (#81), then a redrive with `StartMessageMoveTask`.
- **The lesson:** the "no DLQ flood" goal needs the IAM to be right, not just pacing.

### DynamoDB

**Q: How does one account get exactly one place?**
- Each place is the item `EVENT#<id>` / `USER#<sub>`, created with
  `ConditionExpression: attribute_not_exists(SK)`.
- A second join by the same account fails the condition and gets the existing place.
- Positions come from one atomic `ADD next_position :n` per batch, so numbers never collide.

**Q: Why on-demand?**
- The sale is a spike from zero: new on-demand tables start at 4,000 writes and 12,000 reads a
  second, with no capacity planning.
- At 50k we needed about 830 writes/s at join and about 3,300 reads/s at the position peak.

### EventBridge Scheduler valve, fairness

**Q: How is admission fair?**
- Everyone who joins before the sale start is in a pre-queue. At the start the starter shuffles
  them (random `shuffle_key`) and numbers them; later arrivals get numbers in join order.
- The valve raises `serving_up_to` by the admission rate every minute; your number ≤ serving
  means you're admitted.
- Refreshing the page doesn't help: one place per account.

**Q: What is backpressure here?**
- **The rule:** every minute a Lambda reads the booking API's ALB p95 and 5xx rate. Unhealthy
  (p95 > 0.5 s or 5xx > 1%) → rate × 0.7; healthy → rate × 1.2 + 1, up to the organiser's
  ceiling.
- **At 50k:** 600 → 420 → 294 → 205 → 143 a minute while p95 was 4–13 s, then back to 600 once
  p95 was 55 ms.
- **The point:** the queue absorbs the pressure instead of the database.

---

## 5. Booking core

### FastAPI

**Q: Sync or async routes?**
- Sync routes for database work: FastAPI runs them in a 40-thread pool, so blocking SQLAlchemy
  calls don't block the event loop.
- **What went wrong:** mock-pay's checkout handler was `async def` but called blocking code,
  freezing its single process. I moved the work to the thread pool.
- **What I added:** a slow-request log (threads busy, DB connections checked out). It's what
  proved the real bottleneck.

### RDS PostgreSQL

**Q: How do you guarantee a seat is never sold twice?**
1. A per-buyer advisory lock, so two requests from the same buyer run one at a time.
2. The per-buyer limit check.
3. `UPDATE seats SET status='held' … WHERE id IN (SELECT … FOR UPDATE ORDER BY id) AND
   status='available'`. Rows are locked in id order (no deadlocks), and the loser re-checks the
   status after the winner commits.
4. If fewer rows updated than asked → 409 and roll back.
5. A partial unique index on sold order items is the last guard.

Verified with 7 SQL checks after every run: 0 oversold.

**Q: Why `lock_timeout = 2s`?**
Under contention it's better to answer "seats are busy, try again" (409) than to pile up waiting
transactions that hold connections.

**Q: Multi-AZ and PITR, what did you measure?**
- **Multi-AZ:** in the FIS drill the primary failed over from 1a to 1b.
- **Point-in-time restore** to a new instance: **RTO 11.1 minutes**, RPO about 4 minutes
  (continuous backups). The copy was deleted after.

**Q: Tell me about the 79 max_connections bug.**
- **The formula:** `max_connections` = `LEAST(DBInstanceClassMemory/9531392, 5000)`, which is
  **79** on a t4g.micro.
- **The mistake:** I estimated about 112, and 8 pods × (5 + 5) plus workers exceeded it.
  Postgres refused with "remaining connection slots are reserved for … rds_reserved".
- **The fix (#86):** size the pool from the instance (5 + 2 per pod on micro, 14 + 6 on small);
  then release the connection before external calls (#88).

### Connection pool

**Q: How do you size a pool?**
- **Budget:** (`max_connections` − reserved − workers and Lambdas) ÷ max pods = per-pod
  connections. About 2/3 base and 1/3 overflow; `pool_timeout` 10 s so starved requests fail
  fast.
- **Hold time:** keep it short. Commit, then close before calling Step Functions, Kinesis or the
  payment provider.

### Alembic

**Q: How do migrations run?**
- `alembic upgrade head` runs as an Argo CD sync hook Job (wave −5) before the pods roll out.
- Migrations are additive and backward-compatible, e.g. `0004_order_buyer_email` adds a nullable
  column, so old and new pods can run side by side during a canary.

### Redis

**Q: What is a cache stampede and how do you prevent it?**
- **What it is:** when a hot key expires, many requests rebuild it from the database at once.
- **How SurgeGate prevents it:**
  - a fresh copy (1 s TTL) and a stale copy (60 s);
  - `SET NX` lock: one request rebuilds, the others get the stale copy (stale-while-revalidate);
  - with no stale copy yet, they wait up to 1 s for the builder (single flight).
- **What changed on 1 Dec:** holds no longer delete the map; at a sale start that meant one
  2,000-seat rebuild per hold.

**Q: Redis down?**
It's only a cache: every call falls back to PostgreSQL. A test proves it.

---

## 6. Async + payments

**Q: How do holds expire?**
- **The timer:** each hold starts a Step Functions execution that waits 10 minutes, then calls
  the release Lambda.
- **The release:** it frees the seats only if the hold is still active, with the same lock order
  as the order worker, so confirm and release never race.
- **Why not cron:** a cron sweep would be coarse, and in-memory timers die with the pod.

**Q: Idempotency keys?**
- `POST /orders` needs an `Idempotency-Key` (UUID per checkout attempt).
- Same key → same order (201 the first time, 200 after); a key reused for another hold → 422.
- The provider call happens once per order; a retry finishes a half-done order.

**Q: How do you verify webhooks?**
- HMAC-SHA256 over the **raw** body (never re-serialised), constant-time compare.
- Missing → 400, bad → 400, too big → 413.
- Only `payment.captured`/`failed` are queued; SQS down → 503, so the provider retries.

**Q: What makes the order worker exactly once?**
- One transaction per message: lock the order, then insert the payment with a unique
  provider-payment id. A duplicate is a no-op ("duplicate").
- 39 redriven copies of 3 jobs produced **exactly 3 emails**.

**Q: What is the late-payment rule?**
If the hold was already released when the payment arrives:
- **all seats still free and within the per-buyer limit** → re-hold and sell (`paid_late`);
- **otherwise** → refund automatically. Refunds are idempotent: the same refund is returned if
  asked twice.

**Q: Retry and reconciliation, why both?**
- **The incident:** in the AZ drill one webhook got a 502 right after the cut and was sent once,
  so the paid order stayed pending until I re-sent it.
- **Retries (#89):** mock-pay now retries until a 2xx (5 tries over about 5 minutes, like
  Razorpay).
- **Reconciliation:** a CronJob every 2 minutes asks the provider about orders pending for more
  than 2 minutes, through the same exactly-once path. A later webhook becomes a `duplicate`.

**Q: Why a mock provider (ADR 004)?**
- A real gateway needs a merchant account and KYC.
- The mock is Razorpay-shaped (orders API, checkout page, signed webhooks, refunds), so switching
  is a config change.
- Test switches: duplicate webhooks, bad signatures, delays.

**Q: Did you use an outbox?**
- Sale events are published after commit, best-effort; they're analytics, not money.
- Money-critical side effects (ticket jobs) are queued from the worker, and a 5-minute sweep
  re-queues paid orders without an email. That's a pragmatic outbox.

---

## 7. Events

**Q: EventBridge vs Kinesis vs MSK?**
- **Kinesis** for ordered, high-rate sale events with several consumers.
- **EventBridge** for routing, Scheduler, Pipes (Kinesis → bus) and the archive for replay.
- **Not MSK:** it costs far more for this size and was blocked on the Free plan (ADR 002).

**Q: Shards, on-demand and partition keys?**
- **Partition key:** the event id, so one sale's events stay ordered.
- **Capacity:** one provisioned shard takes 1,000 records/s, so dev uses 1 shard and demo uses
  on-demand (4,000/s from the start).
- **Producers:** best-effort; a Kinesis error never fails a booking.

**Q: How do stream consumers handle bad records?**
- `bisect_batch_on_function_error` plus an on-failure destination (SQS), so a poison record is
  isolated instead of blocking the shard.
- Checkpoints advance only on success.

**Q: Analytics?**
- A consumer writes gzip JSONL to S3; a Glue table maps it; Athena queries it with SQL.
- No servers, pay per query.

**Q: Live dashboard latency?**
Event → organiser screen in **0.3–3.7 s**: Kinesis → Lambda → WebSocket push.

---

## 8. Tickets

**Q: SES sandbox issues?**
- **Limits:** 200 emails/day, 1 per second, verified recipients only.
- **In demo:** every email goes to `success@simulator.amazonses.com`, which doesn't count toward
  the daily quota but still counts toward the rate. The worker is paced to 1 per second.
- **Deliverability:** Gmail put mail in spam because a domain with DMARC is needed (future work).
- **No idempotency key in SES:** so the worker claims the order first and records the message id
  after.

**Q: How do the PDF and QR work?**
- One QR per seat, carrying a signed ticket token.
- The PDF goes to S3 with the KMS key, and "My tickets" gives 5-minute presigned links.
- Paid → email in **3.3 s** in dev.

**Q: How is check-in once-only?**
- The gate verifies the signature, `typ` and event, then runs
  `UPDATE tickets SET used_at = now() WHERE id = :tid AND used_at IS NULL`.
- A second scan updates 0 rows → "already used".

---

## 9. Kubernetes

**Q: Node groups vs Karpenter?**
- **Managed node group:** 2 × t3.medium as the base.
- **Karpenter:** adds app nodes on demand. A separate **Spot-only, tainted** NodePool runs the k6
  generators (3 × r6a/r5a 2xlarge at 50k, about $0.12/h each), so they never share nodes with
  the app.

**Q: What went wrong with Karpenter?**
- **Policy too large:** its controller policy exceeded the 6,144-character managed-policy limit
  (`enable_inline_policy`).
- **Orphaned node:** Terraform removed the controller before its nodes, so a node held the
  security group and the destroy hung. Fix: delete the NodePools first, so Karpenter drains its
  own nodes.
- **Spot role:** Spot needed `AWSServiceRoleForEC2Spot` in the account.

**Q: How do pods get AWS permissions?**
- EKS Pod Identity: one IAM role per service account (booking API, order worker, mock-pay,
  pre-scaler, k6), least privilege.
- No access keys; IMDS hop limit 1, so pods can't use the node's role.

**Q: How does traffic reach pods?**
- Terraform owns the ALB and target group; the Load Balancer Controller's TargetGroupBinding
  registers pod IPs.
- The namespace has the readiness-gate label, so a new pod is Ready only when the ALB sees it
  healthy.

**Q: HPA and pre-scaling?**
- **HPA:** 2–8 pods at 60% CPU (metrics-server add-on).
- **Pre-scaler:** a CronJob raises the HPA minimum 15 minutes before a sale (8 in demo), so no
  cold pods join mid-burst. Argo CD ignores that field.
- **Measured:** the 3rd pod was ready 9 minutes before a test sale.

**Q: Graceful shutdown?**
- **The symptom:** the canary test showed 11–31 ALB 502/504s at every scale-down.
- **The fix:** `preStop sleep 15` (the ALB deregisters the pod), uvicorn
  `--timeout-graceful-shutdown 20`, grace period 45 s, plus the readiness gate.
- **Result:** 0 errors over 2 full restarts (10,800 requests).

---

## 10. Delivery

### Terraform

**Q: How is it organised?**
- **Layout:** 14 modules; envs `dev`, `demo`, `shared`; `bootstrap` for the state bucket, OIDC
  roles and budget.
- **State:** S3 with the native lock file.
- **Rules:** every apply is a saved plan (`plan -out`, then apply that file); tags via
  `default_tags`.

**Q: Plan files: why?**
What you reviewed is exactly what's applied. A plain `apply` would re-plan and could change under
you, e.g. a teammate merged meanwhile.

**Q: The "stacking trap"?**
- **What happened:** planning from `main` while an applied PR was still unmerged showed
  **destroys** of what that PR created (e.g. the Rollouts controller, 5 resources).
- **The rule:** plan from the branch that matches what's applied, or merge first.

**Q: When did you use `state rm`?**
- Twice, with explicit approval, when teardowns hit ordering bugs: the CloudFront VPC origin
  (27 Nov) and the WAF ACL (30 Nov).
- **The steps:** back up the state, remove only the stuck entries (nothing deleted in AWS),
  apply, then delete the detached object with one API call.
- **The permanent fix:** `create_before_destroy` (#77, #83).

**Q: What does create_before_destroy fix here?**
- When Terraform deletes a resource that another resource only updates, the default order is
  "destroy first". CloudFront still referenced it, so the delete failed.
- With the flag, the dependent update runs first.
- **Gotcha:** the setting is read from state, so it only helps objects created after you add it.

### GitHub Actions + OIDC

**Q: How does CI get AWS access?**
- GitHub's OIDC token is exchanged for a short-lived role (`AssumeRoleWithWebIdentity`).
- Roles are scoped by repo and branch: plan (read-only), apply, ECR push. No AWS keys in GitHub.

### ECR + Trivy

**Q: Describe the image gates.**
- **Two gates:** Trivy fails on fixable HIGH/CRITICAL before the push; after the push, the ECR
  scan gate fails on any HIGH/CRITICAL.
- **Exceptions:** `.trivyignore.yaml` holds the accepted findings (CVE, reason, expiry date);
  expired entries count again.
- **The base image change:** Debian slim had 9 unfixable HIGHs, so I moved to Alpine: 0
  HIGH/CRITICAL; p95 +15% (under my 20% limit), CPU +6%, memory −13%.

### Helm + Argo CD

**Q: How does a deploy happen?**
1. CI commits the new image tag to `values.yaml`.
2. Argo CD (app-of-apps) notices within a minute and syncs.
3. The migration hook Job runs first.

- **demo** uses the same charts plus a generated `values-demo.yaml` (from `terraform output`).
- **Lesson:** Argo's first sync used committed placeholders, so the real config arrived as a
  canary.

### Argo Rollouts

**Q: How does the canary decide?**
- **Steps:** 25% → analysis → 50% → analysis → 100%.
- **AnalysisTemplate:** reads the target group's 5xx rate and p95 from CloudWatch: 3 min initial
  delay (ALB metrics lag), 5-minute window of 1-minute points, 2 failures abort.
- **No data = failure:** fewer than 10 requests a minute counts as 100% errors.
- **Measured:** a broken release (50% errors, `/healthz` still green) aborted **5 min 57 s**
  after the merge and fully rolled back **9 s** later.

**Q: Downside of "no data = failure"?**
- You need traffic during every release.
- I run steady k6 (20 req/s inside the cluster) during rollouts. Without it the first demo canary
  aborted, which was correct behaviour.

---

## 11. Observability + SRE

**Q: What's on the sale-room dashboard?**
- Queue: joins, waiting, admitted, admission rate.
- Edge: requests, 4xx/5xx, WAF blocks.
- Booking: ALB p95/5xx and pods.
- Downstream: DynamoDB, Kinesis, Lambda errors and throttles.

**Q: SLOs and burn-rate alarms?**
- **SLOs:** join success 99.9%, booking p95 0.5 s, payment backlog, ticket latency.
- **Alarms:** 14, multi-window burn rate (e.g. 5xx > 14.4× the error budget over 5 minutes).
  Each links to a runbook and goes to SNS email.

**Q: Tracing?**
- OpenTelemetry SDK → the CloudWatch agent's OTLP receiver → X-Ray, with Transaction Search
  enabled (it was the reason for the first "0 traces").
- 10% sampling in dev, 1% in demo.
- No SQL spans: the SQLAlchemy instrumentation didn't support 2.1 yet.

**Q: Container Insights cost?**
About $0.60/day on dev, so it's on in demo only; dev keeps just the OTLP traces.

---

## 12. Reliability testing

**Q: How do you get 50,000 real VUs?**
- **Shards:** 10 k6 Jobs × 5,000 VUs on Spot nodes inside the cluster; 1 VU = 1 fan with its own
  1-hour token.
- **Memory:** about 0.2 MB per idle VU, so 3 nodes are enough.
- **Counting:** results add up each shard's `vus_max`, so the count is real.

**Q: Why inside the cluster?**
- A fixed egress IP for the WAF allow rule.
- No laptop bandwidth limit.
- Spread over CloudFront IPs, so no single NAT destination hits 55,000 connections.

**Q: 10k and 50k results?**
- **50k:** joins 100%, 0 oversold, 3.85M requests, backpressure 600 → 143 → 600.
- **Booking p95:** above the SLO in the first minutes of each sale; that led to the
  connection-budget work.

**Q: The FIS AZ drill?**
- **The experiment:** cut ap-south-1a (the RDS primary's AZ) for 5 minutes, plus a forced RDS
  failover, during a 10k sale; k6 pinned to 1b.
- **Results:** 38.9% booking errors during the cut, healthy ~2 minutes after, 0 oversold, 1 lost
  order → 0 after a webhook re-send.
- **What changed:** webhook retries + reconciliation.

**Q: RTO and RPO?**
- **RTO** = how long to recover: 11.1 minutes for a point-in-time restore.
- **RPO** = how much data you can lose: about 4 minutes (age of the latest restorable time).

---

## 13. Security

**Q: GuardDuty, Security Hub, Config, CloudTrail: how set up?**
- **CloudTrail:** one multi-region trail, management events, log-file validation.
- **GuardDuty:** EKS audit logs + S3 data events.
- **Security Hub:** FSBP standard only.
- **Config:** only the 27 resource types FSBP needs, no snapshots (about $0.02/day).
- **Off-switch:** `make security-off` removes the paid ones before the trials end.

**Q: FSBP score?**
- **73%** on Day 10. Free fixes since: Config service-linked role, SSM public sharing off, EBS
  encryption by default, account S3 Block Public Access, password policy, the default VPC's
  security group.
- **Accepted with reasons:** paid controls (Inspector, extra GuardDuty, Macie, VPC endpoints).

**Q: KMS and Secrets Manager?**
- **KMS:** a customer key for the ticket PDFs, analytics data and secrets.
- **Secrets Manager:** every signing key and credential; the RDS master is RDS-managed and
  rotates every 7 days.
- **Terraform:** generates some secrets as write-only, so values never enter state.

**Q: Least privilege examples?**
- **Lambdas:** each has its own role, e.g. the issuer Lambda can read only the public JWKS
  parameter, not the private key.
- **Pods:** each service account has its own role.
- **Canary controller:** only `cloudwatch:GetMetricData`.

**Q: App-level security bugs you fixed?**
- **CSV injection:** cells starting with `= + - @` in the attendee export are escaped with `'`.
- **Open redirect:** the payment return URL must match an allow-list of origins.
- **Tenancy:** the organiser's tenant comes only from the token.

**Q: How did you keep the load-test issuer safe?**
Demo only, buyer only, own `iss`/`aud`, ≤ 1 h tokens, private key readable only by the k6 role,
and everything removed by one Terraform switch after each test. Dev config was shown unchanged.

---

## 14. Cost

**Q: Hourly vs per-use?**
- **Hourly:** EKS $0.10, NAT $0.056 each, ALB, RDS, ElastiCache, Kinesis shards, WAF prorated.
- **Per-use and ~free idle:** Lambda, API Gateway, SQS, DynamoDB on-demand, S3, CloudFront.
- So the design keeps the hourly parts behind `enable_*` switches: `make up`/`make down`; demo is
  off between windows.

**Q: What did it cost?**
- **$48.17 in November**, about $50.8 to date, all covered by credits.
- **A demo window:** about $0.6/h. Cost per sale event: about $1.3–5.5.
- **The lesson:** leaving dev up all day ($8.5–9.7/day) and a 4-hour idle demo window were the
  biggest waste.

**Q: Budgets?**
AWS Budgets on usage before credits, alerts at $15/$30/$45 (all fired), in Terraform with the
emails kept out of Git.

**Q: Spot?**
- The k6 generators run on Spot (about $0.12/h for an r6a.2xlarge vs about $0.5 on-demand).
- The app stays on-demand, and quotas were raised to 32 on-demand + 32 Spot vCPU.

---

## 15. Frontend

**Q: Why a static buyer site?**
- Next.js static export on S3 behind CloudFront: nothing to scale on the hot path; it's just
  files at the edge.
- The queue and booking are API calls through the same origin, so no CORS.

**Q: Why SSR for the organiser app?**
- The organiser signs in and the app keeps the session in an **HttpOnly, Secure, SameSite**
  cookie, so JavaScript can't read the tokens.
- Server-side calls to the booking API stay inside the cluster.

**Q: CORS?**
- Only `http://localhost:3000` is allowed (local dev). Behind CloudFront the site and APIs are
  same-origin.
- Preflights are allowed through the booking-pass function (`OPTIONS` carries no pass).

---

## 16. Behavioural

**Q: Tell me about an incident you handled.**
- **What happened:** a demo teardown stopped on `WAFAssociatedItemException`: Terraform tried to
  delete the WAF ACL while CloudFront still used it. It had happened before with the VPC origin.
- **What I did:**
  1. stopped and asked before touching state;
  2. backed it up and removed only the stuck entries;
  3. applied the rest, then deleted the detached objects;
  4. wrote the permanent fix (#83).
- **The next teardown:** clean (162 destroyed, 0 errors).

**Q: A trade-off you made?**
- **The choice:** a mock payment provider instead of a real one: faster, no KYC, and I could
  inject duplicates and bad signatures.
- **The cost:** I didn't get Razorpay's own webhook retries, which the AZ drill exposed, so I
  built retries + reconciliation.

**Q: Cutting scope?**
- With a 12-day deadline plus exams, I cut Azure, UI polish, the audit consumer and the custom
  domain.
- I listed them as future work instead of half-building them, and kept the core (fair queue, no
  oversell, exactly-once payments, measured load and failure tests) complete and verified.

**Q: How did you use AI tools?**
- **Honestly:** Claude Code implemented most of the code and Terraform.
- **My part:**
  - designed the architecture and wrote the blueprint and plan;
  - set the rules: no secrets, saved plans, ask before cost or destroys;
  - reviewed every PR;
  - made the decisions: test issuer vs Cognito, Alpine vs slim, what to cut;
  - ran the live tests and drills.
- **Why it worked:** I can explain every part, because each task has a written report with the
  real commands, errors and fixes.

---

## Cheat sheet: 25 numbers to remember

| # | Number | What |
| --- | --- | --- |
| 1 | **50,000** | real virtual users (10 × 5,000 k6 shards, 1 VU = 1 fan) |
| 2 | **0** | oversold seats, every run (7 SQL checks) |
| 3 | **100%** | join success at 50k; 100% of joins numbered |
| 4 | **2,000** | seats per test sale; 2 per buyer |
| 5 | **3.85M** | requests in the 50k run |
| 6 | **600 → 143 → 600** | admission rate (per min) under backpressure |
| 7 | **5 min 57 s** | bad merge → canary abort |
| 8 | **9 s** | abort → full rollback |
| 9 | **10.3%** | requests failed while the bad canary was live |
| 10 | **0** | errors over 2 restarts after the graceful-shutdown fix (was 75) |
| 11 | **79** | max_connections on db.t4g.micro (I assumed ~112) |
| 12 | **15.0 → 7.8 s** | hold p95 after sizing the pool to the limit |
| 13 | **34–40 / 40** | request threads busy during the burst (pool 6/6 checked out) |
| 14 | **38.9%** | booking errors during the 5-min AZ cut |
| 15 | **~2 min** | recovery after the AZ cut |
| 16 | **1 → 0** | lost orders in the AZ drill (webhook re-send; retry + reconcile since) |
| 17 | **11.1 min / ~4 min** | RDS point-in-time restore RTO / RPO |
| 18 | **3.3 s** | paid → ticket email (dev) |
| 19 | **39 → 3** | redriven duplicate jobs → emails sent |
| 20 | **0.3–3.7 s** | sale event → organiser dashboard |
| 21 | **0** | HIGH/CRITICAL in the Alpine image (was 9 HIGH) |
| 22 | **73%** | FSBP score before the free fixes |
| 23 | **5 s / 3,600 s** | CloudFront cache on `/serving` / WAF token immunity |
| 24 | **$48.17** | November spend before credits (~$0.6/h per demo window) |
| 25 | **1,000 / 20** | Lambda concurrency limit / sequencer concurrency at 50k |
