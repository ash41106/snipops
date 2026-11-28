variable "aws_region" {
  description = "Region of the staging environment."
  type        = string
  default     = "us-east-1"
}

variable "aws_account_id" {
  description = "AWS account the provider is allowed to run against."
  type        = string
  default     = "491325678104"
}

variable "staging_ami_id" {
  description = "Amazon Linux 2023 AMI used by staging workers."
  type        = string
  default     = "ami-0b5d7e9f1a3c50001"
}

variable "staging_vpc_id" {
  description = "Staging VPC (managed in the networking stack)."
  type        = string
  default     = "vpc-0stg1a2b3c4d5e6f7"
}

variable "staging_subnet_ids" {
  description = "Private subnets of the staging VPC, one per AZ."
  type        = list(string)
  default     = ["subnet-0stg1a2b3c4d5e601", "subnet-0stg1a2b3c4d5e602"]
}

variable "db_subnet_group_name" {
  description = "DB subnet group used by staging databases."
  type        = string
  default     = "acme-staging"
}

variable "db_security_group_ids" {
  description = "Security groups attached to staging databases."
  type        = list(string)
  default     = ["sg-0stg1a2b3c4d5e611"]
}
