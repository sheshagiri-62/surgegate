# Day 10 summary — planned for Sat 28 Nov, done 25–27 Nov 2026 (+ Task 4 on 1 Dec)

Tasks 1–3 and 5 were done on 25–26 Nov in the same long session as Day 9. Task 4 (the demo
load tests) was built as code on 26 Nov (PR #76) and runs in the "go demo" window on 1 Dec;
its results are in the M5 milestone file. Dev went down on 27 Nov and stayed down
(27 Nov – 1 Dec: exams).

## Finished

| Task | PRs | Report |
| --- | --- | --- |
| 1. Pre-scaling 15 min before a sale; backpressure Lambda lowers the admission rate when p95 > 500 ms | [#65](https://github.com/sheshagiri-62/surgegate/pull/65) [#67](https://github.com/sheshagiri-62/surgegate/pull/67) [#68](https://github.com/sheshagiri-62/surgegate/pull/68) | [task-01-prescale-backpressure](task-01-prescale-backpressure.md) |
| 2. Argo Rollouts canary with automatic rollback (broken release aborted 5 min 57 s after the merge, rolled back 9 s later); graceful-shutdown fix | [#69](https://github.com/sheshagiri-62/surgegate/pull/69)–[#73](https://github.com/sheshagiri-62/surgegate/pull/73) | [task-02-canary-rollback](task-02-canary-rollback.md) |
| 3. GuardDuty, Security Hub (FSBP), Config, CloudTrail; Alpine base image (0 HIGH/CRITICAL); HIGH gate with an expiring exceptions file | [#73](https://github.com/sheshagiri-62/surgegate/pull/73) [#74](https://github.com/sheshagiri-62/surgegate/pull/74) | [task-03-security](task-03-security.md) |
| 4. Demo window: k6 **10,000 and 50,000 real VUs**, 0 oversold both runs, joins 100% at 50k, booking p95 SLO missed, backpressure 600 → 143 → 600 | [#76](https://github.com/sheshagiri-62/surgegate/pull/76)–[#81](https://github.com/sheshagiri-62/surgegate/pull/81) | [task-04-loadtest](task-04-loadtest.md), [phase-5-milestone](../phase-5-milestone.md) |
| 5. Base image upgrade + build gate on HIGH | [#74](https://github.com/sheshagiri-62/surgegate/pull/74) | [task-03-security](task-03-security.md) |

## Task 3: the 24-hour follow-up (measured 30 Nov)

- **AWS Config cost:** $0.07 over 27–30 Nov (27 resource types, continuous, no snapshots), about
  $0.02 a day. GuardDuty and Security Hub are $0 (free trials until about 26 Dec).
- **FSBP score: 73%** (109 of 150 controls with a result pass; 41 fail).
  - Quick, free fixes (to do): Config.1 (use the Config service-linked role), SSM.7 (block
    public sharing of SSM documents), EC2.2 (default security groups with no rules), EC2.7 (EBS
    encryption by default), S3.1 (account-level S3 Block Public Access).
  - Accepted for this project, with the reason:
    - GuardDuty.6–13 and Inspector.1/2/4 (extra paid protections; ECR basic scanning + Trivy cover images);
    - Macie.1 (paid; no personal data in S3 beyond test emails);
    - EC2.55–60 / EC2.10 (VPC interface endpoints, about $7/month each per AZ; NAT is used instead);
    - S3.9 (server access logs), EC2.6 (VPC flow logs) and CloudTrail.5 (trail to CloudWatch Logs): cost, CloudTrail in S3 is enough here;
    - SecretsManager.1: only the RDS secret rotates; signing keys need multi-key verifiers first (see the Task 3 report);
    - DynamoDB.2/6, StepFunctions.1, APIGateway.8/9: small hardening items for after the project.
  - **Check (yours):** IAM.8 / IAM.5 / IAM.2 flag an IAM user `shruthana` (unused credentials,
    no MFA) and IAM.2 flags policies attached directly to users; S3.5/S3.13 flag a bucket
    `multi-region1-content-ap`. Neither was created by this project: please confirm whether
    they should stay.

## Incident: `make down` failed on the CloudFront VPC origin (27 Nov)

`make down` (dev) destroyed 99 of 102 resources, then stopped:

```text
Error: deleting CloudFront VPC Origin (vo_AAyDlmmnJSoBBFVbvDCjUO)
CannotDeleteEntityWhileInUse: The specified VPC origin is currently associated with one or
more distributions. Please disassociate the VPC origin from all distributions before ...
```

- **Cause:** with the ALB gone, the distribution's new config no longer refers to the VPC
  origin, and Terraform ran the VPC-origin delete before the distribution update (the 12
  other updates were waiting behind it). A retry, a `-target` apply and adding
  `create_before_destroy` all failed the same way: Terraform reads that setting from state,
  which is written only when the object is created or updated (needs dev up).
- **Fix (with your OK, one-off):** backed up the state (`terraform state pull`), `terraform
  state rm module.edge.aws_cloudfront_vpc_origin.alb[0]` (state only, nothing deleted), a
  normal saved plan + apply (distribution updated, ALB + its security group destroyed: 0
  added, 10 changed, 2 destroyed), then, once CloudFront showed `Deployed`, one
  `aws cloudfront delete-vpc-origin`. After that: 0 load balancers, `terraform plan` → "No
  changes", CloudFront `/healthz` → 503 (the "dev is down" answer).
- **Permanent fix:** [#77](https://github.com/sheshagiri-62/surgegate/pull/77),
  `create_before_destroy` on the VPC origin. It takes effect from the next `make up`.
- **Lesson:** two resources where the dependent changes (not deleted) and the dependency is
  deleted need `create_before_destroy` from the start; check `make down` after adding any
  resource that CloudFront points at.

## Not finished / open items

- **Booking latency under a sale-start burst** (M5's open SLO) and the demo sequencer concurrency (2 → about 20): see [task-04-loadtest](task-04-loadtest.md) errors 12–13.
- **15 ticket jobs in the demo DLQ** (failed before fix #81; test data), 2,334 queued jobs expire in 4 days. The DLQ alarm emailed you.
- **FSBP quick fixes** (5 controls above), free.
- **Signing-key rotation:** multi-key verifiers for the pass, queue-token and live-token keys.
- **Audit consumer** (Day 8 Task 3) and **Azure** (Day 11 Task 3): moved to future work (your call, 1 Dec).
- **`make security-off` before about 26 Dec.**

## All errors of the day

Full details in each report.

| # | Task | Error | Fix |
| --- | --- | --- | --- |
| 1 | 1 | `Metrics API not available` | metrics-server EKS add-on |
| 2 | 1 | CI demo plan: `coalesce(var.booking_alb_arn_suffix, "")` with a null value | `var.x == null ? "" : var.x` |
| 3 | 1 | `No module named app.prescale` (CronJob created with the old image) | Fixed itself on the next sync |
| 4 | 1 | Lint (`E501`, `S310`), a test calling a stubbed function | Wrapped lines; reason on `noqa`; kept a reference to the real function |
| 5 | 2 | Canary aborted with no data: WAF blocked the laptop's k6 (IPv6, then a changing IPv4) | k6 `onlyIPv4`, then k6 inside the cluster via the NAT EIP |
| 6 | 2 | 75 ALB 502/504 at each pod scale-down | preStop 15 s, grace 45 s, uvicorn graceful shutdown, readiness gate (#72) |
| 7 | 2 | `WAFAssociatedItemException` removing the IP set | IP set always exists (#73) |
| 8 | 2 | Stale bootstrap state lock from a cancelled CI run | `force-unlock` with your OK |
| 9 | 2 | Plan from `main` with #69 unmerged: 5 to destroy (stacking trap) | Not applied; planned from the PR branch |
| 10 | 2 | GitHub outage (`HTTP 502`) | Retried later |
| 11 | 3 | `not subscribed to AWS Security Hub CSPM` | Expected before enabling |
| 12 | 3 | Trivy empty output for 2 of 3 images | Re-ran with a cache volume |
| 13 | 3 | Workflow edit script `AssertionError` | Edited with the editor |
| 14 | 4 | Minting 1,000 tokens took 100 s | Parse the private key once (0.56 s) |
| 15 | 4 | First demo plan: `Invalid count argument` (alarms on an ALB that isn't known yet) | `alb_enabled` (known at plan time) for demo, later dev too |
| 16 | — | `make down`: `CannotDeleteEntityWhileInUse` (VPC origin) | One-off state rm + delete (above); #77 |
| 17 | — | `make lost the Windows environment (USERPROFILE is empty)` | Run make through `cmd //c` |
| 18 | — | Cost Explorer `end date past the beginning of next month` | AWS is in UTC (still 30 Nov): end date 1 Dec |
| 19–32 | 4 | The demo window's 14 errors and findings (Karpenter policy size, authorizer needs the key, placeholder canary, slow shuffle, JWKS/SSM, empty KeyValueStore, SES AccessDenied, lost k6 logs, …) | See [task-04-loadtest](task-04-loadtest.md) §4 |

## Cost

- 25 Nov (Tasks 1–3, k6 + canaries): $4.19. 26 Nov: about $4.
- 27–30 Nov (everything hourly down): $3.49, of which WAF $2.65 (dev web ACL, about $0.88/day).
- **November total before credits: $36.52** (past the $30 budget alert; credits cover it).

## Still running

Nothing hourly (billing-check for dev and demo: all lists empty, 1 Dec). Monthly: dev WAF web
ACL, Config (about $0.02/day), secrets, KMS, RDS snapshots.

## Next

Day 11 on demo: AWS FIS AZ experiment + RDS restore drill (demo kept, hourly parts off). Your call on re-running 50k after a booking-latency fix.
