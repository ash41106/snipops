# -----------------------------------------------------------------------------
# Generic worker fleet. One instance per key of var.worker_nodes; the per-node
# shape (instance type, root disk, AZ) lives in terraform.tfvars so that teams
# can resize their node without touching this file.
# -----------------------------------------------------------------------------

resource "aws_instance" "worker" {
  for_each = var.worker_nodes

  ami                    = var.golden_ami_id
  instance_type          = each.value.instance_type
  availability_zone      = each.value.availability_zone
  subnet_id              = aws_subnet.private[each.value.availability_zone].id
  vpc_security_group_ids = [aws_security_group.app.id]
  iam_instance_profile   = "prod-worker-instance"
  ebs_optimized          = true
  monitoring             = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type           = each.value.root_volume_type
    volume_size           = each.value.root_volume_size
    encrypted             = true
    delete_on_termination = true

    tags = {
      Name = "prod-${each.key}-worker-root"
    }
  }

  tags = {
    Name        = "prod-${each.key}-worker"
    Environment = "prod"
    Service     = each.value.service
    ManagedBy   = "terraform"
  }
}

# Only the ingest node serves HTTP traffic (POST /ingest/* on the public ALB).
resource "aws_lb_target_group_attachment" "ingest" {
  target_group_arn = aws_lb_target_group.ingest.arn
  target_id        = aws_instance.worker["ingest"].id
  port             = 8080
}
