# Security audit trail: kept indefinitely on purpose (SOC 2 evidence).
resource "aws_cloudwatch_log_group" "security_audit" {
  name = "/acme/prod/security-audit"

  tags = {
    Environment = "prod"
    Service     = "security"
  }
}
