# -----------------------------------------------------------------------------
# Block storage that is not a root disk.
# -----------------------------------------------------------------------------

# --- Kafka (self-managed, retired) ---------------------------------------------
# The three brokers moved to Amazon MSK (cluster acme-prod-events) on
# 2026-10-07. The broker instances and their volume attachments were removed in
# that change; the data volumes are kept so we can rebuild a broker from them
# if the MSK cutover has to be rolled back. Rollback window: 30 days
# (RetainUntil tag). Nothing in this repo references these volumes any more.
resource "aws_ebs_volume" "kafka_broker_data_0" {
  availability_zone = "us-east-1a"
  size              = 4000
  type              = "io2"
  iops              = 24000
  encrypted         = true

  tags = {
    Name        = "kafka-broker-0-data"
    Environment = "prod"
    Service     = "kafka"
    ManagedBy   = "terraform"
    RetainUntil = "2026-11-06"
  }
}

resource "aws_ebs_volume" "kafka_broker_data_1" {
  availability_zone = "us-east-1b"
  size              = 4000
  type              = "io2"
  iops              = 24000
  encrypted         = true

  tags = {
    Name        = "kafka-broker-1-data"
    Environment = "prod"
    Service     = "kafka"
    ManagedBy   = "terraform"
    RetainUntil = "2026-11-06"
  }
}

# Broker 2 only carried the low-traffic topics (clickstream sampling), hence the
# smaller disk.
resource "aws_ebs_volume" "kafka_broker_data_2" {
  availability_zone = "us-east-1c"
  size              = 2000
  type              = "io2"
  iops              = 16000
  encrypted         = true

  tags = {
    Name        = "kafka-broker-2-data"
    Environment = "prod"
    Service     = "kafka"
    ManagedBy   = "terraform"
    RetainUntil = "2026-11-06"
  }
}

# --- Long-lived data disks (modules/ebs_storage) -------------------------------
# Created in 2023, before gp3 was our default; they are still gp2.

# Order export archive read by the analytics node (nightly dbt runs).
module "orders_data" {
  source = "../../modules/ebs_storage"

  name              = "orders-data"
  environment       = "prod"
  service           = "orders"
  availability_zone = "us-east-1c"
  size              = 4000
  volume_type       = "gp2"
}

# Lucene index for prod-search-api. Rebuilt from orders-ro in ~3h if lost.
module "search_index_data" {
  source = "../../modules/ebs_storage"

  name              = "search-index-data"
  environment       = "prod"
  service           = "search"
  availability_zone = "us-east-1b"
  size              = 1000
  volume_type       = "gp2"
}

# On-disk image resize cache for checkout (pure cache - safe to lose).
module "media_cache_data" {
  source = "../../modules/ebs_storage"

  name              = "media-cache-data"
  environment       = "prod"
  service           = "media"
  availability_zone = "us-east-1a"
  size              = 750
  volume_type       = "gp2"
}

# --- Ingest spool ----------------------------------------------------------------
# Write-ahead spool for the ingest API: events land here before the batch
# uploader ships them to S3. Sized for 48h of backlog if S3 uploads stall.
resource "aws_ebs_volume" "ingest_spool" {
  availability_zone = "us-east-1a"
  size              = 2000
  type              = "gp2"
  encrypted         = true

  tags = {
    Name        = "ingest-spool"
    Environment = "prod"
    Service     = "ingest"
    ManagedBy   = "terraform"
  }
}

# --- Attachments -----------------------------------------------------------------

resource "aws_volume_attachment" "ingest_spool" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.ingest_spool.id
  instance_id = aws_instance.worker["ingest"].id
}

resource "aws_volume_attachment" "orders_data" {
  device_name = "/dev/sdf"
  volume_id   = module.orders_data.volume_id
  instance_id = aws_instance.worker["analytics"].id
}

resource "aws_volume_attachment" "search_index_data" {
  device_name = "/dev/sdf"
  volume_id   = module.search_index_data.volume_id
  instance_id = aws_instance.search_api.id
}

resource "aws_volume_attachment" "media_cache_data" {
  device_name = "/dev/sdf"
  volume_id   = module.media_cache_data.volume_id
  instance_id = aws_instance.api_worker.id
}
