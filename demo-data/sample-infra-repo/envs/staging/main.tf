# =============================================================================
# acme-corp/infrastructure :: envs/staging
#
# Pre-production playground in us-east-1: the ETL workers, the loadtest
# database clone and the remains of the legacy batch VPC.
#
# State lives in s3://acme-terraform-state/envs/staging/terraform.tfstate.
# =============================================================================

terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  backend "s3" {
    bucket       = "acme-terraform-state"
    key          = "envs/staging/terraform.tfstate"
    region       = "us-east-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Repository = "acme-corp/infrastructure"
      CostCenter = "platform"
    }
  }
}
