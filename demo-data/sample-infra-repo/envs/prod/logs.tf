# -----------------------------------------------------------------------------
# CloudWatch Logs.
# -----------------------------------------------------------------------------

# Access logs of the public API (ALB -> Fluent Bit). Added during the 2025
# launch to debug checkout errors; nobody set a retention.
resource "aws_cloudwatch_log_group" "api_access" {
  name = "/acme/prod/api-access"

  tags = {
    Environment = "prod"
    Service     = "checkout-api"
  }
}

resource "aws_cloudwatch_log_group" "workers" {
  name              = "/acme/prod/workers"
  retention_in_days = 14

  tags = {
    Environment = "prod"
    Service     = "workers"
  }
}
