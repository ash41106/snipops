# -----------------------------------------------------------------------------
# Staging report builder.
#
# Renders the weekly finance PDF export from the staging reporting schema.
# Single node, no load balancer; results are written to the reports bucket.
# -----------------------------------------------------------------------------

resource "aws_instance" "report_builder" {
  ami                  = var.staging_ami_id
  instance_type        = "m5.xlarge"
  subnet_id            = var.staging_subnet_ids[0]
  iam_instance_profile = "staging-reports-instance"
  ebs_optimized        = true
  monitoring           = true

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 50
    encrypted   = true
  }

  tags = {
    Name        = "staging-report-builder"
    Environment = "staging"
    Service     = "reporting"
    ManagedBy   = "terraform"
  }
}
