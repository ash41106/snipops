module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "5.5.0"

  name = "prod"
  cidr = "10.0.0.0/16"
}

# Legacy batch NAT - candidate for removal (FINOPS-2210).
# Traffic moved to the shared egress VPC.
resource "aws_nat_gateway" "legacy_batch" {
  allocation_id = aws_eip.legacy_batch.id
  subnet_id     = module.vpc.public_subnet_ids[0]

  tags = {
    Name = "legacy-batch"
  }
}

resource "aws_eip" "legacy_batch" {
  domain = "vpc"
}

resource "aws_route" "private_nat" {
  route_table_id         = module.vpc.private_route_table_ids[0]
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.legacy_batch.id
}

output "nat_ip" {
  value = aws_nat_gateway.legacy_batch.public_ip
}
