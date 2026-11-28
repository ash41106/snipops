# =============================================================================
# acme-corp/infrastructure :: envs/dev
#
# Sandbox for the data-science team in Mumbai. Dev has no remote state bucket:
# it is applied from a laptop with local state that is not committed, which is
# also why automated tooling cannot map dev resources through the state file.
# =============================================================================

terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = "ap-south-1"

  default_tags {
    tags = {
      Repository = "acme-corp/infrastructure"
      CostCenter = "data-science"
    }
  }
}
