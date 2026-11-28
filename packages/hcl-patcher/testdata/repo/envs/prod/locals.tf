locals {
  common_tags = {
    Service     = "api"
    Environment = "prod"
    ManagedBy   = "terraform"
  }

  # Default instance sizes per tier.
  instance_sizes = {
    small   = "t3.small" # dev-like
    medium  = "t3.medium"
    "large" = "t3.large"
  }
}
