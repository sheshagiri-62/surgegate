# ---------------------------------------------------------------------------
# AZ failure drill with AWS FIS (Day 11 Task 1), demo only, for a test window (enable_chaos).
# One template per AZ; the runner starts the one for the AZ that holds the RDS primary, so the
# drill takes out the database primary as a real AZ outage would:
#   - aws:network:disrupt-connectivity (scope all) on that AZ's public, private and data subnets
#     for 5 minutes (FIS swaps in a deny-all network ACL and restores the original after)
#   - aws:rds:reboot-db-instances with forceFailover: Multi-AZ fails over to the other AZ
# No stop condition: the experiment is short and watched. Cost: $0.10 per action-minute (~$0.6).
# ---------------------------------------------------------------------------
locals {
  tags = merge(var.tags, { Component = "chaos" })
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["fis.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fis" {
  name               = "${var.name}-fis"
  assume_role_policy = data.aws_iam_policy_document.trust.json
  tags               = local.tags
}

resource "aws_iam_role_policy_attachment" "fis" {
  for_each = toset([
    "arn:aws:iam::aws:policy/service-role/AWSFaultInjectionSimulatorNetworkAccess",
    "arn:aws:iam::aws:policy/service-role/AWSFaultInjectionSimulatorRDSAccess",
  ])
  role       = aws_iam_role.fis.name
  policy_arn = each.value
}

resource "aws_cloudwatch_log_group" "fis" {
  name              = "/aws/fis/${var.name}"
  retention_in_days = 7
  tags              = local.tags
}

data "aws_iam_policy_document" "logs" {
  statement {
    actions   = ["logs:CreateLogDelivery", "logs:PutResourcePolicy", "logs:DescribeResourcePolicies", "logs:DescribeLogGroups"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "logs" {
  name   = "fis-logs"
  role   = aws_iam_role.fis.id
  policy = data.aws_iam_policy_document.logs.json
}

resource "aws_fis_experiment_template" "az_outage" {
  for_each    = { for i, az in var.azs : az => i }
  description = "AZ outage drill: cut ${each.key} for ${var.duration} + RDS failover"
  role_arn    = aws_iam_role.fis.arn

  stop_condition {
    source = "none"
  }

  action {
    name      = "cut-az"
    action_id = "aws:network:disrupt-connectivity"
    parameter {
      key   = "duration"
      value = var.duration
    }
    parameter {
      key   = "scope"
      value = "all"
    }
    target {
      key   = "Subnets"
      value = "az-subnets"
    }
  }

  action {
    name      = "rds-failover"
    action_id = "aws:rds:reboot-db-instances"
    parameter {
      key   = "forceFailover"
      value = "true"
    }
    target {
      key   = "DBInstances"
      value = "db"
    }
  }

  target {
    name           = "az-subnets"
    resource_type  = "aws:ec2:subnet"
    selection_mode = "ALL"
    resource_arns = [for id in [var.public_subnet_ids[each.value], var.private_subnet_ids[each.value], var.data_subnet_ids[each.value]] :
    "arn:aws:ec2:${var.region}:${var.account_id}:subnet/${id}"]
  }

  target {
    name           = "db"
    resource_type  = "aws:rds:db"
    selection_mode = "ALL"
    resource_arns  = [var.db_instance_arn]
  }

  log_configuration {
    log_schema_version = 2
    cloudwatch_logs_configuration {
      log_group_arn = "${aws_cloudwatch_log_group.fis.arn}:*"
    }
  }

  tags = merge(local.tags, { Name = "${var.name}-az-outage-${each.key}" })

  depends_on = [aws_iam_role_policy.logs, aws_iam_role_policy_attachment.fis]
}
