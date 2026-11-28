# -----------------------------------------------------------------------------
# modules/ebs_storage
#
# One encrypted, tagged EBS data volume. We use it for data disks that must
# outlive the instance they are attached to (order exports, search index,
# media cache). Attachments live in the calling stack (aws_volume_attachment)
# so an instance can be replaced without touching the data.
#
# Performance knobs, by volume type:
#   * gp2      - iops/throughput are ignored; performance scales with size
#                (3 IOPS per GiB, 100 IOPS floor, 250 MiB/s ceiling).
#   * gp3      - 3,000 IOPS / 125 MiB/s are included in the GiB price. Only
#                set iops / throughput when a workload needs more than that.
#   * io1/io2  - iops is required.
#
# Owner: platform-team (#platform-oncall)
# -----------------------------------------------------------------------------

terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.0"
    }
  }
}

resource "aws_ebs_volume" "this" {
  availability_zone = var.availability_zone
  size              = var.size
  type              = var.volume_type

  # null => AWS default for the volume type (see the header comment).
  iops       = var.iops
  throughput = var.throughput

  encrypted  = true
  kms_key_id = var.kms_key_id

  # Data volumes are also covered by the AWS Backup plan "acme-daily-35d"; the
  # final snapshot is a cheap extra net for an accidental `terraform destroy`.
  final_snapshot = var.final_snapshot

  tags = merge(var.tags, {
    Name        = var.name
    Environment = var.environment
    Service     = var.service
    ManagedBy   = "terraform"
  })
}
