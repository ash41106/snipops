# Worker pools driven by var.worker_nodes (see terraform.tfvars).
resource "aws_instance" "worker" {
  for_each = var.worker_nodes

  ami           = "ami-0abcdef1234567890"
  instance_type = each.value.instance_type
  subnet_id     = module.vpc.private_subnet_ids[0]

  tags = merge(local.common_tags, {
    Name = "worker-${each.key}"
    Size = local.instance_sizes["small"]
  })
}
