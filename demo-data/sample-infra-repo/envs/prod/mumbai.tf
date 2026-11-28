# -----------------------------------------------------------------------------
# Mumbai (ap-south-1): payroll batch host and its small VPC.
#
# Every resource here must set `provider = aws.mumbai`.
# -----------------------------------------------------------------------------

resource "aws_vpc" "mumbai" {
  provider   = aws.mumbai
  cidr_block = "10.40.0.0/16"

  tags = {
    Name        = "prod-mumbai-vpc"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}

resource "aws_subnet" "mumbai_private" {
  provider          = aws.mumbai
  vpc_id            = aws_vpc.mumbai.id
  availability_zone = "ap-south-1a"
  cidr_block        = "10.40.0.0/20"

  tags = {
    Name        = "prod-mumbai-private-a"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}

resource "aws_security_group" "mumbai_batch" {
  provider    = aws.mumbai
  name        = "prod-mumbai-batch-sg"
  description = "Batch hosts: outbound only, administered through SSM"
  vpc_id      = aws_vpc.mumbai.id

  egress {
    description = "All outbound"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name        = "prod-mumbai-batch-sg"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}

# Payroll batch (India payroll run). A cron job on the 1st of every month
# computes salaries for ~40k employees and pins the CPU at ~90% for around nine
# hours; the rest of the month the box is nearly idle. It is deliberately sized
# for the monthly peak - do not shrink it, the run has a hard SLA of the 2nd.
resource "aws_instance" "payroll_batch" {
  provider = aws.mumbai

  ami                    = var.mumbai_ami_id
  instance_type          = "m5.4xlarge"
  availability_zone      = "ap-south-1a"
  subnet_id              = aws_subnet.mumbai_private.id
  vpc_security_group_ids = [aws_security_group.mumbai_batch.id]
  iam_instance_profile   = "prod-payroll-instance"
  ebs_optimized          = true
  monitoring             = true

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
  }

  root_block_device {
    volume_type           = "gp2"
    volume_size           = 300
    encrypted             = true
    delete_on_termination = true

    tags = {
      Name = "prod-payroll-batch-root"
    }
  }

  tags = {
    Name        = "prod-payroll-batch"
    Environment = "prod"
    Service     = "payroll"
    ManagedBy   = "terraform"
  }
}

# --- Public side (hosts the DR standby, see dr.tf) ---------------------------

resource "aws_internet_gateway" "mumbai" {
  provider = aws.mumbai
  vpc_id   = aws_vpc.mumbai.id

  tags = {
    Name        = "prod-mumbai-igw"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}

resource "aws_subnet" "mumbai_public" {
  provider          = aws.mumbai
  vpc_id            = aws_vpc.mumbai.id
  availability_zone = "ap-south-1b"
  cidr_block        = "10.40.16.0/20"

  tags = {
    Name        = "prod-mumbai-public-b"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}

resource "aws_route_table" "mumbai_public" {
  provider = aws.mumbai
  vpc_id   = aws_vpc.mumbai.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.mumbai.id
  }

  tags = {
    Name        = "prod-mumbai-public-rt"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}

resource "aws_route_table_association" "mumbai_public" {
  provider       = aws.mumbai
  subnet_id      = aws_subnet.mumbai_public.id
  route_table_id = aws_route_table.mumbai_public.id
}

resource "aws_security_group" "mumbai_app" {
  provider    = aws.mumbai
  name        = "prod-mumbai-app-sg"
  description = "India storefront node: HTTPS from the internet"
  vpc_id      = aws_vpc.mumbai.id

  ingress {
    description = "HTTPS"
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
    Name        = "prod-mumbai-app-sg"
    Environment = "prod"
    ManagedBy   = "terraform"
  }
}
