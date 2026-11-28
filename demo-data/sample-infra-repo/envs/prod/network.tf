# -----------------------------------------------------------------------------
# Core production network (us-east-1): VPC, subnets, egress, edge ALB, DNS.
# -----------------------------------------------------------------------------

resource "aws_vpc" "core" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name        = "acme-prod-core-vpc"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }
}

resource "aws_internet_gateway" "core" {
  vpc_id = aws_vpc.core.id

  tags = {
    Name        = "acme-prod-core-igw"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }
}

resource "aws_subnet" "public" {
  for_each = local.azs

  vpc_id                  = aws_vpc.core.id
  availability_zone       = each.key
  cidr_block              = each.value.public_cidr
  map_public_ip_on_launch = false

  tags = {
    Name        = "acme-prod-public-${each.key}"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
    Tier        = "public"
  }
}

resource "aws_subnet" "private" {
  for_each = local.azs

  vpc_id            = aws_vpc.core.id
  availability_zone = each.key
  cidr_block        = each.value.private_cidr

  tags = {
    Name        = "acme-prod-private-${each.key}"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
    Tier        = "private"
  }
}

# --- Egress ----------------------------------------------------------------------
# A single NAT in us-east-1a for all private subnets. Cross-AZ NAT traffic costs
# ~$0.01/GB extra; one NAT per AZ was cheaper only above ~3 TB/month per AZ.

resource "aws_eip" "core_nat" {
  domain = "vpc"

  tags = {
    Name        = "prod-core-nat-ip"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }
}

resource "aws_nat_gateway" "core" {
  allocation_id     = aws_eip.core_nat.id
  subnet_id         = aws_subnet.public["us-east-1a"].id
  connectivity_type = "public"

  tags = {
    Name        = "prod-core-nat"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }

  depends_on = [aws_internet_gateway.core]
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.core.id

  tags = {
    Name        = "acme-prod-public-rt"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}

resource "aws_route" "public_internet" {
  route_table_id         = aws_route_table.public.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.core.id
}

resource "aws_route_table_association" "public" {
  for_each = aws_subnet.public

  subnet_id      = each.value.id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.core.id

  tags = {
    Name        = "acme-prod-private-rt"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}

resource "aws_route" "private_nat" {
  route_table_id         = aws_route_table.private.id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.core.id
}

resource "aws_route_table_association" "private" {
  for_each = aws_subnet.private

  subnet_id      = each.value.id
  route_table_id = aws_route_table.private.id
}

# --- Legacy bastion ---------------------------------------------------------------
# The bastion host was retired in favour of SSM Session Manager. Its Elastic IP
# is kept because two partner SFTP allow-lists were still pinned to it; the
# address is published as the `legacy_bastion_ip` output (outputs.tf) and read
# by the partner-integrations stack via terraform_remote_state.
resource "aws_eip" "legacy_bastion" {
  domain = "vpc"

  tags = {
    Name        = "legacy-bastion-ip"
    Environment = "prod"
    Service     = "bastion"
    ManagedBy   = "terraform"
  }
}

# --- Security groups ----------------------------------------------------------------

resource "aws_security_group" "alb" {
  name        = "prod-public-alb-sg"
  description = "Public HTTPS into prod-public-alb"
  vpc_id      = aws_vpc.core.id

  ingress {
    description = "HTTPS from the internet (CloudFront + direct API clients)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "All outbound"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name        = "prod-public-alb-sg"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }
}

resource "aws_security_group" "app" {
  name        = "prod-app-sg"
  description = "App tier: checkout, search and the worker fleet"
  vpc_id      = aws_vpc.core.id

  ingress {
    description     = "App port from the public ALB"
    from_port       = 8080
    to_port         = 8080
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }

  egress {
    description = "All outbound (via prod-core-nat)"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name        = "prod-app-sg"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }
}

# --- Edge load balancer -------------------------------------------------------------

resource "aws_lb" "public" {
  name                       = "prod-public-alb"
  internal                   = false
  load_balancer_type         = "application"
  security_groups            = [aws_security_group.alb.id]
  subnets                    = [for az, subnet in aws_subnet.public : subnet.id]
  idle_timeout               = 60
  drop_invalid_header_fields = true
  enable_deletion_protection = true

  tags = {
    Name        = "prod-public-alb"
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }
}

resource "aws_lb_target_group" "checkout" {
  name                 = "prod-checkout-api-tg"
  port                 = 8080
  protocol             = "HTTP"
  vpc_id               = aws_vpc.core.id
  target_type          = "instance"
  deregistration_delay = 30

  health_check {
    path                = "/actuator/health/readiness"
    matcher             = "200"
    interval            = 15
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }

  tags = {
    Name        = "prod-checkout-api-tg"
    Environment = "prod"
    Service     = "checkout"
    ManagedBy   = "terraform"
  }
}

resource "aws_lb_target_group" "search" {
  name                 = "prod-search-api-tg"
  port                 = 8080
  protocol             = "HTTP"
  vpc_id               = aws_vpc.core.id
  target_type          = "instance"
  deregistration_delay = 30

  health_check {
    path                = "/healthz"
    matcher             = "200"
    interval            = 15
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }

  tags = {
    Name        = "prod-search-api-tg"
    Environment = "prod"
    Service     = "search"
    ManagedBy   = "terraform"
  }
}

resource "aws_lb_target_group" "ingest" {
  name                 = "prod-ingest-tg"
  port                 = 8080
  protocol             = "HTTP"
  vpc_id               = aws_vpc.core.id
  target_type          = "instance"
  deregistration_delay = 60

  health_check {
    path                = "/ping"
    matcher             = "200"
    interval            = 10
    healthy_threshold   = 2
    unhealthy_threshold = 2
  }

  tags = {
    Name        = "prod-ingest-tg"
    Environment = "prod"
    Service     = "ingest"
    ManagedBy   = "terraform"
  }
}

resource "aws_lb_listener" "https" {
  load_balancer_arn = aws_lb.public.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.acm_certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.checkout.arn
  }
}

resource "aws_lb_listener_rule" "search" {
  listener_arn = aws_lb_listener.https.arn
  priority     = 10

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.search.arn
  }

  condition {
    path_pattern {
      values = ["/api/search/*", "/search/*"]
    }
  }
}

resource "aws_lb_listener_rule" "ingest" {
  listener_arn = aws_lb_listener.https.arn
  priority     = 20

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.ingest.arn
  }

  condition {
    path_pattern {
      values = ["/ingest/*"]
    }
  }
}

# --- DNS ---------------------------------------------------------------------------

# Private zone for service discovery inside the core VPC.
resource "aws_route53_zone" "internal" {
  name    = "acme.internal"
  comment = "Private service names for acme-prod-core-vpc"

  vpc {
    vpc_id = aws_vpc.core.id
  }

  tags = {
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }
}

# Public zone of the India storefront (records in dr.tf).
resource "aws_route53_zone" "acme_in" {
  name    = "acme.in"
  comment = "India storefront"

  tags = {
    Environment = "prod"
    Service     = "network"
    ManagedBy   = "terraform"
  }
}
