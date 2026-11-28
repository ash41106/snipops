# Outputs are consumed by other stacks through terraform_remote_state
# (acme-corp/partner-integrations, acme-corp/observability). Treat them as an
# API: removing one breaks a downstream plan.

output "alb_dns_name" {
  description = "DNS name of prod-public-alb (CloudFront origin)."
  value       = aws_lb.public.dns_name
}

output "core_nat_public_ip" {
  description = "Egress IP of the production VPC (give this to partners that allow-list us)."
  value       = aws_eip.core_nat.public_ip
}

output "legacy_bastion_ip" {
  description = "Old bastion address, still allow-listed by two partner SFTP servers."
  value       = aws_eip.legacy_bastion.public_ip
}

output "checkout_api_private_ip" {
  description = "Private IP of prod-checkout-api (used by the PSP webhook relay)."
  value       = aws_instance.api_worker.private_ip
}

output "orders_primary_endpoint" {
  description = "Writer endpoint of orders-db."
  value       = aws_db_instance.orders_primary.address
}

output "orders_ro_fqdn" {
  description = "Read-only endpoint (weighted across both replicas)."
  value       = aws_route53_record.orders_ro_a.fqdn
}
