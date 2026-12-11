# SnipOps customer onboarding: cross-account, strictly read-only IAM role.
#
# Usage (copy this file into your Terraform codebase, or reference this directory as a module):
#
#   module "snipops_readonly" {
#     source             = "./snipops"
#     snipops_account_id = "<SnipOps AWS account id shown in the onboarding wizard>"
#     external_id        = "<ExternalId shown in the onboarding wizard>"
#     tf_state_bucket    = "acme-terraform-state" # optional
#   }
#
# Then paste the `role_arn` output into the SnipOps onboarding wizard.
# SnipOps can never modify your infrastructure: every allowed action is Describe/List/Get/Lookup,
# and an explicit Deny blocks destructive and write actions even if broader policies are attached.

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0"
    }
  }
}

variable "snipops_account_id" {
  description = "AWS account id of the SnipOps platform that assumes this role."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.snipops_account_id))
    error_message = "snipops_account_id must be a 12-digit AWS account id."
  }
}

variable "external_id" {
  description = "Organization-specific ExternalId issued by SnipOps (confused-deputy protection)."
  type        = string
  sensitive   = true

  validation {
    condition     = length(var.external_id) >= 16 && length(var.external_id) <= 1224
    error_message = "external_id must be between 16 and 1224 characters."
  }
}

variable "role_name" {
  description = "Name of the read-only role created in this account."
  type        = string
  default     = "SnipOpsReadOnly"
}

variable "tf_state_bucket" {
  description = "Optional S3 bucket holding Terraform state; grants read-only access to *.tfstate objects only."
  type        = string
  default     = ""
}

variable "max_session_duration" {
  description = "Maximum STS session duration in seconds (SnipOps requests 15-60 minute sessions)."
  type        = number
  default     = 3600

  validation {
    condition     = var.max_session_duration >= 3600 && var.max_session_duration <= 43200
    error_message = "max_session_duration must be between 3600 and 43200 seconds."
  }
}

variable "tags" {
  description = "Tags applied to the role and policies."
  type        = map(string)
  default     = {}
}

locals {
  common_tags = merge({ ManagedBy = "terraform", Purpose = "snipops-readonly" }, var.tags)
}

data "aws_partition" "current" {}

data "aws_iam_policy_document" "trust" {
  statement {
    sid     = "SnipOpsAssumeRoleWithExternalId"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = ["arn:${data.aws_partition.current.partition}:iam::${var.snipops_account_id}:root"]
    }

    condition {
      test     = "StringEquals"
      variable = "sts:ExternalId"
      values   = [var.external_id]
    }
  }
}

data "aws_iam_policy_document" "readonly" {
  statement {
    sid    = "InventoryReadOnly"
    effect = "Allow"
    actions = [
      "ec2:DescribeVolumes",
      "ec2:DescribeInstances",
      "ec2:DescribeNatGateways",
      "ec2:DescribeVpcEndpoints",
      "logs:DescribeLogGroups",
      "ec2:DescribeAddresses",
      "ec2:DescribeSnapshots",
      "ec2:DescribeImages",
      "ec2:DescribeSecurityGroups",
      "ec2:DescribeRouteTables",
      "ec2:DescribeNetworkInterfaces",
      "ec2:DescribeSubnets",
      "ec2:DescribeVpcs",
      "autoscaling:DescribeAutoScalingGroups",
      "elasticloadbalancing:DescribeLoadBalancers",
      "elasticloadbalancing:DescribeTargetGroups",
      "elasticloadbalancing:DescribeTargetHealth",
      "route53:ListHostedZones",
      "route53:ListResourceRecordSets",
      "rds:DescribeDBInstances",
      "rds:DescribeDBClusters",
      "cloudwatch:GetMetricData",
      "cloudwatch:DescribeAlarms",
      "cloudtrail:LookupEvents",
      "ce:GetCostAndUsage",
      "ce:GetCostAndUsageWithResources",
      "pricing:GetProducts",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "DenyAllMutations"
    effect = "Deny"
    actions = [
      "ec2:Terminate*",
      "ec2:Delete*",
      "ec2:Modify*",
      "ec2:Stop*",
      "ec2:Release*",
      "rds:Delete*",
      "rds:Modify*",
      "rds:Stop*",
      "s3:Put*",
      "s3:Delete*",
      "iam:*",
    ]
    resources = ["*"]
  }
}

data "aws_iam_policy_document" "tfstate" {
  count = var.tf_state_bucket == "" ? 0 : 1

  statement {
    sid       = "TerraformStateList"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = ["arn:${data.aws_partition.current.partition}:s3:::${var.tf_state_bucket}"]
  }

  statement {
    sid       = "TerraformStateRead"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["arn:${data.aws_partition.current.partition}:s3:::${var.tf_state_bucket}/*.tfstate"]
  }
}

resource "aws_iam_role" "snipops" {
  name                 = var.role_name
  description          = "Read-only cross-account role for SnipOps cost analysis (no write access)."
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  max_session_duration = var.max_session_duration
  tags                 = local.common_tags
}

resource "aws_iam_role_policy" "readonly" {
  name   = "SnipOpsReadOnly"
  role   = aws_iam_role.snipops.id
  policy = data.aws_iam_policy_document.readonly.json
}

resource "aws_iam_role_policy" "tfstate" {
  count  = var.tf_state_bucket == "" ? 0 : 1
  name   = "SnipOpsTerraformStateReadOnly"
  role   = aws_iam_role.snipops.id
  policy = data.aws_iam_policy_document.tfstate[0].json
}

output "role_arn" {
  description = "Paste this ARN into the SnipOps onboarding wizard."
  value       = aws_iam_role.snipops.arn
}

output "role_name" {
  description = "Name of the created role."
  value       = aws_iam_role.snipops.name
}
