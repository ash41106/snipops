# =============================================================================
# acme-corp/infrastructure :: envs/prod
#
# us-east-1 (N. Virginia) runs the storefront: checkout, search, ingest and the
# orders database. ap-south-1 (Mumbai) runs payroll batch and the India
# storefront's warm failover node (mumbai.tf / dr.tf).
#
# State lives in s3://acme-terraform-state/envs/prod/terraform.tfstate.
# Applies run ONLY from the `terraform-ci` GitHub Actions role on merge to
# main. Please never `terraform apply` prod from a laptop.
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
    key          = "envs/prod/terraform.tfstate"
    region       = "us-east-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.aws_region

  # Guard rail: refuse to run against any other account.
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Repository = "acme-corp/infrastructure"
      CostCenter = "platform"
    }
  }
}

# Mumbai. Every resource in mumbai.tf / dr.tf must set `provider = aws.mumbai`.
provider "aws" {
  alias  = "mumbai"
  region = "ap-south-1"

  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Repository = "acme-corp/infrastructure"
      CostCenter = "platform"
    }
  }
}

locals {
  # One public + one private subnet per AZ. The private /19s hold the app tier
  # and the orders database; the public /22s only hold the ALB and the NAT.
  azs = {
    "us-east-1a" = { private_cidr = "10.20.0.0/19", public_cidr = "10.20.96.0/22" }
    "us-east-1b" = { private_cidr = "10.20.32.0/19", public_cidr = "10.20.100.0/22" }
    "us-east-1c" = { private_cidr = "10.20.64.0/19", public_cidr = "10.20.104.0/22" }
  }
}
