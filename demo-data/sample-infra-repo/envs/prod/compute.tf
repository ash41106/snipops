# -----------------------------------------------------------------------------
# Customer-facing API tier (us-east-1).
#
# Both services sit behind prod-public-alb (network.tf). The app pipeline
# deploys new builds through SSM; Terraform only owns the instance shape,
# networking and the root disk.
# -----------------------------------------------------------------------------

# Checkout API (Java 21 / Spring Boot 3): cart, payment intents and order
# placement. Talks to orders-db through the RW endpoint (database.tf).
#
# Historical note: the resource is still called `api_worker` because checkout
# was the first API in this repo. Renaming it means a `moved` block plus a
# state migration - not worth it.
#
# Sizing: went to m5.2xlarge during the 2025 re-platforming, when the JVM ran
# with a 24 GiB heap. The heap is 6 GiB since the Spring Boot 3 upgrade.
resource "aws_instance" "api_worker" {
  ami                    = var.golden_ami_id
  instance_type          = "m5.2xlarge"
  availability_zone      = "us-east-1a"
  subnet_id              = aws_subnet.private["us-east-1a"].id
  vpc_security_group_ids = [aws_security_group.app.id]
  iam_instance_profile   = "prod-app-instance"
  ebs_optimized          = true
  monitoring             = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type           = "gp2"
    volume_size           = 200
    encrypted             = true
    delete_on_termination = true

    tags = {
      Name = "prod-checkout-api-root"
    }
  }

  tags = {
    Name        = "prod-checkout-api"
    Environment = "prod"
    Service     = "checkout"
    ManagedBy   = "terraform"
  }
}

resource "aws_lb_target_group_attachment" "api_worker" {
  target_group_arn = aws_lb_target_group.checkout.arn
  target_id        = aws_instance.api_worker.id
  port             = 8080
}

# Search API (OpenSearch-compatible query layer over the local Lucene index on
# search-index-data, see storage.tf).
resource "aws_instance" "search_api" {
  ami                    = var.golden_ami_id
  instance_type          = "m5.2xlarge" # temporary bump for the catalog reindex (SRCH-412), revert after cutover
  availability_zone      = "us-east-1b"
  subnet_id              = aws_subnet.private["us-east-1b"].id
  vpc_security_group_ids = [aws_security_group.app.id]
  iam_instance_profile   = "prod-app-instance"
  ebs_optimized          = true
  monitoring             = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type           = "gp2"
    volume_size           = 200
    encrypted             = true
    delete_on_termination = true

    tags = {
      Name = "prod-search-api-root"
    }
  }

  tags = {
    Name        = "prod-search-api"
    Environment = "prod"
    Service     = "search"
    ManagedBy   = "terraform"
  }
}

resource "aws_lb_target_group_attachment" "search_api" {
  target_group_arn = aws_lb_target_group.search.arn
  target_id        = aws_instance.search_api.id
  port             = 8080
}
