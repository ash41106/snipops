# -----------------------------------------------------------------------------
# Staging network leftovers.
#
# legacy-batch-vpc hosted the 2023 nightly batch jobs. The jobs moved to the
# main staging VPC; the VPC, its NAT gateway and the routes that point at it
# are still here and still billed.
# -----------------------------------------------------------------------------

resource "aws_vpc" "legacy_batch" {
  cidr_block = "10.60.0.0/16"

  tags = {
    Name        = "legacy-batch-vpc"
    Environment = "staging"
    ManagedBy   = "terraform"
  }
}

resource "aws_subnet" "legacy_batch_public" {
  vpc_id     = aws_vpc.legacy_batch.id
  cidr_block = "10.60.0.0/24"

  tags = {
    Name        = "legacy-batch-public"
    Environment = "staging"
    ManagedBy   = "terraform"
  }
}

resource "aws_subnet" "legacy_batch_private" {
  vpc_id     = aws_vpc.legacy_batch.id
  cidr_block = "10.60.16.0/20"

  tags = {
    Name        = "legacy-batch-private"
    Environment = "staging"
    ManagedBy   = "terraform"
  }
}

resource "aws_eip" "legacy_batch_nat" {
  domain = "vpc"

  tags = {
    Name        = "legacy-batch-nat-ip"
    Environment = "staging"
    ManagedBy   = "terraform"
  }
}

resource "aws_nat_gateway" "legacy_batch" {
  allocation_id = aws_eip.legacy_batch_nat.id
  subnet_id     = aws_subnet.legacy_batch_public.id

  tags = {
    Name        = "legacy-batch-nat"
    Environment = "staging"
    ManagedBy   = "terraform"
  }
}

resource "aws_route_table" "legacy_batch_private" {
  vpc_id = aws_vpc.legacy_batch.id

  tags = {
    Name        = "legacy-batch-private-rt"
    Environment = "staging"
    ManagedBy   = "terraform"
  }
}

resource "aws_route" "legacy_batch_private_nat" {
  route_table_id         = aws_route_table.legacy_batch_private.id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.legacy_batch.id
}

resource "aws_route_table_association" "legacy_batch_private" {
  subnet_id      = aws_subnet.legacy_batch_private.id
  route_table_id = aws_route_table.legacy_batch_private.id
}

# Elastic IP of the old site-to-site VPN endpoint (decommissioned 2025). The
# customer gateway was deleted, the address was left behind.
resource "aws_eip" "old_vpn" {
  domain = "vpc"

  tags = {
    Name        = "old-vpn-ip"
    Environment = "staging"
    ManagedBy   = "terraform"
  }
}
