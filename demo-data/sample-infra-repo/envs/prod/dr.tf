# -----------------------------------------------------------------------------
# India storefront failover (checkout.acme.in).
#
# Normal path: checkout.acme.in -> PRIMARY alias -> prod-public-alb (us-east-1).
# If the Route53 health check on the ALB fails, DNS flips to the SECONDARY
# record, which points at the warm node in Mumbai below. TTL is 60s, so a
# failover takes ~2-3 minutes end to end.
# -----------------------------------------------------------------------------

resource "aws_route53_health_check" "checkout_primary" {
  fqdn              = aws_lb.public.dns_name
  port              = 443
  type              = "HTTPS"
  resource_path     = "/actuator/health/readiness"
  failure_threshold = 3
  request_interval  = 30

  tags = {
    Name        = "checkout-primary-alb"
    Environment = "prod"
    Service     = "checkout"
    ManagedBy   = "terraform"
  }
}

# ##############################################################################
# !! READ BEFORE CHANGING !!
#
# Diwali/Black-Friday cold failover - keep warm, do not downsize.
#
# This node looks idle on every dashboard (~1% CPU) because it only takes
# traffic when us-east-1 is unhealthy. During the Diwali + Black-Friday peak
# (Oct-Nov) it must absorb full India checkout traffic within minutes, so it
# stays running at full size: an m5.4xlarge needs no warm-up and no capacity
# reservation. Do not stop, downsize or delete it before the Q4 review.
#
# Owner: Priya Sharma (platform) - OPS-2210
# ##############################################################################
resource "aws_instance" "dr_standby" {
  provider = aws.mumbai

  ami                         = var.mumbai_ami_id
  instance_type               = "m5.4xlarge"
  availability_zone           = "ap-south-1b"
  subnet_id                   = aws_subnet.mumbai_public.id
  vpc_security_group_ids      = [aws_security_group.mumbai_app.id]
  associate_public_ip_address = true
  iam_instance_profile        = "prod-app-instance"
  ebs_optimized               = true
  monitoring                  = true
  disable_api_termination     = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type           = "gp2"
    volume_size           = 300
    encrypted             = true
    delete_on_termination = true

    tags = {
      Name = "prod-dr-standby-mumbai-root"
    }
  }

  tags = {
    Name        = "prod-dr-standby-mumbai"
    Environment = "prod"
    Service     = "checkout"
    ManagedBy   = "terraform"
    Role        = "cold-standby"
    FailoverFor = "prod-checkout-api"
  }
}

resource "aws_route53_record" "checkout_primary" {
  zone_id         = aws_route53_zone.acme_in.zone_id
  name            = "checkout.acme.in"
  type            = "A"
  set_identifier  = "us-east-1-primary"
  health_check_id = aws_route53_health_check.checkout_primary.id

  failover_routing_policy {
    type = "PRIMARY"
  }

  alias {
    name                   = aws_lb.public.dns_name
    zone_id                = aws_lb.public.zone_id
    evaluate_target_health = true
  }
}

resource "aws_route53_record" "checkout_secondary" {
  zone_id        = aws_route53_zone.acme_in.zone_id
  name           = "checkout.acme.in"
  type           = "A"
  ttl            = 60
  set_identifier = "mumbai-secondary"
  records        = [aws_instance.dr_standby.public_ip]

  failover_routing_policy {
    type = "SECONDARY"
  }
}

# Pages on-call if the warm node itself is broken - a failover target that
# fails its status checks is worse than none.
resource "aws_cloudwatch_metric_alarm" "dr_standby_status_check" {
  provider = aws.mumbai

  alarm_name          = "prod-dr-standby-mumbai-status-check"
  alarm_description   = "Status check failing on the India checkout failover node"
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 5
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [var.mumbai_alarm_topic_arn]
  ok_actions          = [var.mumbai_alarm_topic_arn]

  dimensions = {
    InstanceId = aws_instance.dr_standby.id
  }

  tags = {
    Environment = "prod"
    Service     = "checkout"
    ManagedBy   = "terraform"
  }
}
