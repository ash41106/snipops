variable "aws_region" {
  description = "Primary region for production."
  type        = string
  default     = "us-east-1"
}

variable "aws_account_id" {
  description = "Production AWS account (acme-prod). The provider refuses to run anywhere else."
  type        = string
  default     = "491325678104"
}

variable "vpc_cidr" {
  description = "CIDR of the core production VPC."
  type        = string
  default     = "10.20.0.0/16"
}

variable "golden_ami_id" {
  description = "Hardened Amazon Linux 2023 golden image (golden-ami-base-2025), us-east-1."
  type        = string
  default     = "ami-0b5d7e9f1a3c50001"
}

variable "mumbai_ami_id" {
  description = "Amazon Linux 2023 AMI for ap-south-1 (the golden image is not copied to Mumbai yet)."
  type        = string
  default     = "ami-06f1c9a8d2b4e3071"
}

variable "acm_certificate_arn" {
  description = "Wildcard certificate for *.acme.io / *.acme.in served by prod-public-alb."
  type        = string
  default     = "arn:aws:acm:us-east-1:491325678104:certificate/5f0c2d1e-8a7b-4c3d-9e6f-1a2b3c4d5e6f"
}

variable "alarm_topic_arn" {
  description = "SNS topic that pages the platform on-call (PagerDuty integration)."
  type        = string
  default     = "arn:aws:sns:us-east-1:491325678104:platform-oncall"
}

variable "mumbai_alarm_topic_arn" {
  description = "SNS topic in ap-south-1 that pages the platform on-call."
  type        = string
  default     = "arn:aws:sns:ap-south-1:491325678104:platform-oncall-mumbai"
}

variable "rds_monitoring_role_arn" {
  description = "IAM role used by RDS Enhanced Monitoring (managed in acme-corp/iam)."
  type        = string
  default     = "arn:aws:iam::491325678104:role/rds-enhanced-monitoring"
}

variable "worker_nodes" {
  description = <<-EOT
    Generic worker fleet (workers.tf). The map key becomes the Name tag
    `prod-<key>-worker`. Values are set per node in terraform.tfvars.
  EOT
  type = map(object({
    instance_type     = string
    availability_zone = string
    root_volume_type  = string
    root_volume_size  = number
    service           = string
  }))
}
