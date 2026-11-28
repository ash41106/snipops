variable "name" {
  description = "Value of the Name tag, e.g. \"orders-data\"."
  type        = string
}

variable "environment" {
  description = "Environment tag (prod | staging | dev)."
  type        = string

  validation {
    condition     = contains(["prod", "staging", "dev"], var.environment)
    error_message = "environment must be one of prod, staging or dev."
  }
}

variable "service" {
  description = "Owning service, used for the Service tag and cost allocation."
  type        = string
}

variable "availability_zone" {
  description = "AZ of the volume. Must match the AZ of the instance it is attached to."
  type        = string
}

variable "size" {
  description = "Volume size in GiB. EBS volumes can grow online but never shrink."
  type        = number
}

variable "volume_type" {
  description = "EBS volume type. New volumes should use gp3; gp2 is kept only for volumes created before 2024."
  type        = string
  default     = "gp3"

  validation {
    condition     = contains(["gp2", "gp3", "io1", "io2", "st1", "sc1"], var.volume_type)
    error_message = "volume_type must be one of gp2, gp3, io1, io2, st1 or sc1."
  }
}

variable "iops" {
  description = "Provisioned IOPS (gp3 above the 3,000 baseline, io1/io2). null = type default."
  type        = number
  default     = null
}

variable "throughput" {
  description = "Provisioned throughput in MiB/s (gp3 only, above the 125 MiB/s baseline). null = type default."
  type        = number
  default     = null
}

variable "kms_key_id" {
  description = "KMS key ARN. null = the account default EBS key (alias/aws/ebs)."
  type        = string
  default     = null
}

variable "final_snapshot" {
  description = "Take a final snapshot when the volume is destroyed."
  type        = bool
  default     = true
}

variable "tags" {
  description = "Extra tags merged under the standard Name/Environment/Service/ManagedBy tags."
  type        = map(string)
  default     = {}
}
