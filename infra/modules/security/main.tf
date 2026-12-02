# ---------------------------------------------------------------------------
# Account security (Day 10 Task 3), one region (ap-south-1):
#   CloudTrail  - one multi-region trail, management events only (the first copy is free),
#                 log-file validation, S3 (SSE-S3), 90-day lifecycle. Always on.
#   GuardDuty   - threat detection; 30-day free trial. EKS audit logs + S3 data events on;
#                 Runtime Monitoring, malware scans, RDS and Lambda protection off.
#   Security Hub - CSPM with the AWS Foundational Security Best Practices standard only;
#                 30-day free trial.
#   AWS Config  - the recorder Security Hub needs: ONLY the resource types FSBP checks here
#                 (not "all resources"), one recorder, no periodic snapshots. Not in the trial:
#                 ~$0.003 per configuration item recorded.
# enable_paid_services = false (make security-off) removes GuardDuty, Security Hub and the
# Config recorder before the free trials end (~26 Dec 2026); the trail stays (free).
# Free account hardening at the end (Day 12 FSBP quick fixes): SSM.7, EC2.7, S3.1, IAM.7, EC2.2.
# ---------------------------------------------------------------------------
data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  tags    = merge(var.tags, { Component = "security" })
  account = data.aws_caller_identity.current.account_id
  region  = data.aws_region.current.region
  paid    = var.enable_paid_services ? 1 : 0
}

# --- CloudTrail ------------------------------------------------------------------------------
resource "aws_s3_bucket" "trail" {
  bucket        = "${var.name}-cloudtrail-${local.account}"
  force_destroy = false # audit logs: never deleted by a terraform destroy by accident
  tags          = local.tags
}

resource "aws_s3_bucket_public_access_block" "trail" {
  bucket                  = aws_s3_bucket.trail.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "trail" {
  bucket = aws_s3_bucket.trail.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "trail" {
  bucket = aws_s3_bucket.trail.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "trail" {
  bucket = aws_s3_bucket.trail.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "trail" {
  bucket = aws_s3_bucket.trail.id
  rule {
    id     = "expire"
    status = "Enabled"
    filter {}
    expiration {
      days = var.trail_retention_days
    }
    noncurrent_version_expiration {
      noncurrent_days = 7
    }
  }
}

data "aws_iam_policy_document" "trail_bucket" {
  statement {
    sid       = "CloudTrailAclCheck"
    actions   = ["s3:GetBucketAcl"]
    resources = [aws_s3_bucket.trail.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudtrail.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceArn"
      values   = ["arn:aws:cloudtrail:${local.region}:${local.account}:trail/${var.name}"]
    }
  }
  statement {
    sid       = "CloudTrailWrite"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.trail.arn}/AWSLogs/${local.account}/*"]
    principals {
      type        = "Service"
      identifiers = ["cloudtrail.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceArn"
      values   = ["arn:aws:cloudtrail:${local.region}:${local.account}:trail/${var.name}"]
    }
  }
  statement {
    sid       = "ConfigAclCheck"
    actions   = ["s3:GetBucketAcl", "s3:ListBucket"]
    resources = [aws_s3_bucket.trail.arn]
    principals {
      type        = "Service"
      identifiers = ["config.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
  statement {
    sid       = "ConfigWrite"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.trail.arn}/config/AWSLogs/${local.account}/Config/*"]
    principals {
      type        = "Service"
      identifiers = ["config.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.trail.arn,
      "${aws_s3_bucket.trail.arn}/*",
    ]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "trail" {
  bucket     = aws_s3_bucket.trail.id
  policy     = data.aws_iam_policy_document.trail_bucket.json
  depends_on = [aws_s3_bucket_public_access_block.trail]
}

resource "aws_cloudtrail" "this" {
  name                          = var.name
  s3_bucket_name                = aws_s3_bucket.trail.id
  is_multi_region_trail         = true
  include_global_service_events = true
  enable_log_file_validation    = true
  tags                          = local.tags

  event_selector {
    read_write_type           = "All"
    include_management_events = true # management events only: the first copy is free
  }

  depends_on = [aws_s3_bucket_policy.trail]
}

# --- GuardDuty -------------------------------------------------------------------------------
resource "aws_guardduty_detector" "this" {
  count                        = local.paid
  enable                       = true
  finding_publishing_frequency = "SIX_HOURS"
  tags                         = local.tags
}

resource "aws_guardduty_detector_feature" "this" {
  for_each = var.enable_paid_services ? {
    EKS_AUDIT_LOGS         = "ENABLED"
    S3_DATA_EVENTS         = "ENABLED"
    EBS_MALWARE_PROTECTION = "DISABLED"
    RDS_LOGIN_EVENTS       = "DISABLED"
    LAMBDA_NETWORK_LOGS    = "DISABLED"
    RUNTIME_MONITORING     = "DISABLED" # would add an agent to every node
  } : {}
  detector_id = aws_guardduty_detector.this[0].id
  name        = each.key
  status      = each.value
}

# --- AWS Config (only what FSBP checks) ------------------------------------------------------
# FSBP Config.1 wants the recorder on AWS Config's service-linked role (Day 12 quick fix;
# replaces the custom surgegate-config-recorder role).
resource "aws_iam_service_linked_role" "config" {
  count            = local.paid
  aws_service_name = "config.amazonaws.com"
  description      = "AWS Config recorder (FSBP Config.1)"
}

resource "aws_config_configuration_recorder" "this" {
  count    = local.paid
  name     = var.name
  role_arn = aws_iam_service_linked_role.config[0].arn

  recording_group {
    all_supported                 = false
    include_global_resource_types = false
    recording_strategy {
      use_only = "INCLUSION_BY_RESOURCE_TYPES"
    }
    resource_types = var.config_resource_types
  }

  recording_mode {
    recording_frequency = "CONTINUOUS"
  }
}

resource "aws_config_delivery_channel" "this" {
  count          = local.paid
  name           = var.name
  s3_bucket_name = aws_s3_bucket.trail.id
  s3_key_prefix  = "config"
  # no snapshot_delivery_properties: no periodic configuration snapshots
  depends_on = [aws_config_configuration_recorder.this, aws_s3_bucket_policy.trail]
}

resource "aws_config_configuration_recorder_status" "this" {
  count      = local.paid
  name       = aws_config_configuration_recorder.this[0].name
  is_enabled = true
  depends_on = [aws_config_delivery_channel.this]
}

# --- Security Hub (CSPM, FSBP only) ----------------------------------------------------------
resource "aws_securityhub_account" "this" {
  count                     = local.paid
  enable_default_standards  = false # only FSBP below (CIS etc. would add checks)
  control_finding_generator = "SECURITY_CONTROL"
  auto_enable_controls      = true
  depends_on                = [aws_config_configuration_recorder_status.this]
}

resource "aws_securityhub_standards_subscription" "fsbp" {
  count         = local.paid
  standards_arn = "arn:aws:securityhub:${local.region}::standards/aws-foundational-security-best-practices/v/1.0.0"
  depends_on    = [aws_securityhub_account.this]
}

# --- Free account-level hardening (Day 12: Security Hub FSBP quick fixes) ---------------------
# SSM.7: no public sharing of SSM documents.
resource "aws_ssm_service_setting" "documents_no_public_sharing" {
  setting_id    = "arn:aws:ssm:${local.region}:${local.account}:servicesetting/ssm/documents/console/public-sharing-permission"
  setting_value = "Disable"
}

# EC2.7: every new EBS volume encrypted (aws/ebs key; our launch templates already encrypt).
resource "aws_ebs_encryption_by_default" "this" {
  enabled = true
}

# S3.1: account-level Block Public Access (no bucket here is public; the buyer site is served
# through CloudFront OAC).
resource "aws_s3_account_public_access_block" "this" {
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# IAM.7: strong password policy for IAM users with a console password. No max age, so no
# existing password is forced to change.
resource "aws_iam_account_password_policy" "this" {
  minimum_password_length        = 14
  require_lowercase_characters   = true
  require_uppercase_characters   = true
  require_numbers                = true
  require_symbols                = true
  allow_users_to_change_password = true
  password_reuse_prevention      = 5
}

# EC2.2: the account's DEFAULT VPC (172.31/16, unused) keeps a default security group with
# allow rules; managing it with no rules removes them. Our own VPCs already do this
# (modules/network).
data "aws_vpc" "default" {
  default = true
}

resource "aws_default_security_group" "default_vpc" {
  vpc_id = data.aws_vpc.default.id
  tags   = merge(local.tags, { Name = "default-vpc-default-deny" })
}
