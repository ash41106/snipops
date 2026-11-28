# ---------------------------------------------------------------------------
# Compute tier - prod
# Owned by platform-team. Do NOT resize without a change ticket.
# ---------------------------------------------------------------------------

# API worker fleet member.
# Rightsized 2025-03: see FINOPS-1234
resource "aws_instance" "api_worker" {
  ami           = "ami-0abcdef1234567890" # golden image
  instance_type = "m5.2xlarge"            # was m5.4xlarge
  subnet_id     = module.vpc.private_subnet_ids[0]

  # Keep IMDSv2 enforced.
  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_size = 100
    volume_type = "gp2" # TODO: move to gp3
    encrypted   = true
  }

  user_data = <<-EOT
    #!/bin/bash
    echo "instance_type = m5.2xlarge" >> /etc/motd
  EOT

  tags = merge(local.common_tags, {
    Name = "api-worker"
  })
}

# Data volume for the API tier.
module "storage" {
  source = "./modules/ebs"

  # volume settings
  name        = "data"
  volume_type = "gp3"
  size        = 500 # GiB

  tags = local.common_tags
}
