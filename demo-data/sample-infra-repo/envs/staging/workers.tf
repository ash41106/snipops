# -----------------------------------------------------------------------------
# Staging ETL workers.
#
# Two nodes consume the nightly order-export queue and push parsed batches to
# the staging API (target group staging-etl-api-tg, owned by the networking
# stack). The pipeline was re-pointed at the managed Glue jobs and the workers
# were pulled from the target group, but nobody removed them from Terraform.
# -----------------------------------------------------------------------------

resource "aws_instance" "etl_worker" {
  count = 2

  ami                  = var.staging_ami_id
  instance_type        = "r5.4xlarge"
  subnet_id            = var.staging_subnet_ids[count.index % length(var.staging_subnet_ids)]
  iam_instance_profile = "staging-etl-instance"
  ebs_optimized        = true
  monitoring           = true

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 100
    encrypted   = true
  }

  tags = {
    Name        = "staging-etl-worker-${count.index + 1}"
    Environment = "staging"
    Service     = "etl"
    ManagedBy   = "terraform"
  }
}
