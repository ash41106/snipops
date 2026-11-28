output "volume_id" {
  description = "ID of the EBS volume (vol-...)."
  value       = aws_ebs_volume.this.id
}

output "arn" {
  description = "ARN of the EBS volume."
  value       = aws_ebs_volume.this.arn
}

output "volume_type" {
  description = "Effective volume type."
  value       = aws_ebs_volume.this.type
}

output "size" {
  description = "Volume size in GiB."
  value       = aws_ebs_volume.this.size
}
