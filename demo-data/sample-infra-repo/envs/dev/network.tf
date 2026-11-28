# -----------------------------------------------------------------------------
# ml-poc VPC (Mumbai): the 2025 recommendation-model proof of concept. The PoC
# ended with the team re-org; the NAT gateway kept running.
# -----------------------------------------------------------------------------

resource "aws_vpc" "ml_poc" {
  cidr_block = "10.80.0.0/16"

  tags = {
    Name        = "ml-poc-vpc"
    Environment = "dev"
    ManagedBy   = "terraform"
  }
}

resource "aws_subnet" "ml_poc_public" {
  vpc_id     = aws_vpc.ml_poc.id
  cidr_block = "10.80.0.0/24"

  tags = {
    Name        = "ml-poc-public"
    Environment = "dev"
    ManagedBy   = "terraform"
  }
}

resource "aws_eip" "ml_poc_nat" {
  domain = "vpc"

  tags = {
    Name        = "ml-poc-nat-ip"
    Environment = "dev"
    ManagedBy   = "terraform"
  }
}

resource "aws_nat_gateway" "ml_poc" {
  allocation_id = aws_eip.ml_poc_nat.id
  subnet_id     = aws_subnet.ml_poc_public.id

  tags = {
    Name        = "ml-poc-nat"
    Environment = "dev"
    ManagedBy   = "terraform"
  }
}
