# -----------------------------------------------------------------------------
# orders-db: PostgreSQL 16 for checkout + order history.
#
#   orders-db.acme.internal  -> primary (read/write)
#   orders-ro.acme.internal  -> weighted CNAME across the two read replicas
#
# Credentials: the master password is generated and rotated by RDS in Secrets
# Manager (manage_master_user_password). Apps use IAM-issued per-service users.
# -----------------------------------------------------------------------------

resource "aws_security_group" "orders_db" {
  name        = "prod-orders-db-sg"
  description = "PostgreSQL access to orders-db from the app tier"
  vpc_id      = aws_vpc.core.id

  ingress {
    description     = "PostgreSQL from app tier"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }

  egress {
    description = "All outbound"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name        = "prod-orders-db-sg"
    Environment = "prod"
    Service     = "orders"
    ManagedBy   = "terraform"
  }
}

resource "aws_db_subnet_group" "orders" {
  name       = "acme-prod-orders"
  subnet_ids = [for az, subnet in aws_subnet.private : subnet.id]

  tags = {
    Name        = "acme-prod-orders"
    Environment = "prod"
    Service     = "orders"
    ManagedBy   = "terraform"
  }
}

resource "aws_db_parameter_group" "orders_pg16" {
  name        = "acme-orders-pg16"
  family      = "postgres16"
  description = "orders-db tuning (shared by primary and replicas)"

  parameter {
    name  = "log_min_duration_statement"
    value = "500"
  }

  parameter {
    name  = "idle_in_transaction_session_timeout"
    value = "60000"
  }

  parameter {
    name         = "shared_preload_libraries"
    value        = "pg_stat_statements"
    apply_method = "pending-reboot"
  }

  tags = {
    Environment = "prod"
    Service     = "orders"
    ManagedBy   = "terraform"
  }
}

# Primary. Multi-AZ, 14 days of PITR, deletion protection on.
resource "aws_db_instance" "orders_primary" {
  identifier     = "acme-prod-orders-primary"
  engine         = "postgres"
  engine_version = "16.4"
  instance_class = "db.r5.8xlarge"
  multi_az       = true

  allocated_storage     = 3000
  max_allocated_storage = 6000
  storage_type          = "gp3"
  storage_encrypted     = true

  db_name                     = "orders"
  username                    = "orders_admin"
  manage_master_user_password = true

  db_subnet_group_name   = aws_db_subnet_group.orders.name
  parameter_group_name   = aws_db_parameter_group.orders_pg16.name
  vpc_security_group_ids = [aws_security_group.orders_db.id]

  backup_retention_period      = 14
  backup_window                = "03:00-03:30"
  maintenance_window           = "sun:05:00-sun:05:45"
  performance_insights_enabled = true
  monitoring_interval          = 60
  monitoring_role_arn          = var.rds_monitoring_role_arn
  auto_minor_version_upgrade   = true
  deletion_protection          = true
  copy_tags_to_snapshot        = true
  skip_final_snapshot          = false
  final_snapshot_identifier    = "acme-prod-orders-primary-final"

  tags = {
    Environment = "prod"
    Service     = "orders"
    ManagedBy   = "terraform"
  }
}

# Read replicas behind orders-ro (reporting, the search indexer and the admin
# back-office). They were created in 2024 with the primary's shape and have
# never been revisited; replica lag alarms live in acme-corp/observability.
resource "aws_db_instance" "orders_replica_a" {
  identifier          = "acme-prod-orders-replica-1"
  replicate_source_db = aws_db_instance.orders_primary.identifier
  instance_class      = "db.r5.8xlarge"
  multi_az            = true
  storage_type        = "gp3"
  storage_encrypted   = true

  parameter_group_name   = aws_db_parameter_group.orders_pg16.name
  vpc_security_group_ids = [aws_security_group.orders_db.id]

  performance_insights_enabled = true
  monitoring_interval          = 60
  monitoring_role_arn          = var.rds_monitoring_role_arn
  auto_minor_version_upgrade   = true
  skip_final_snapshot          = true

  tags = {
    Environment = "prod"
    Service     = "orders"
    ManagedBy   = "terraform"
  }
}

resource "aws_db_instance" "orders_replica_b" {
  identifier          = "acme-prod-orders-replica-2"
  replicate_source_db = aws_db_instance.orders_primary.identifier
  instance_class      = "db.r5.8xlarge"
  multi_az            = true
  storage_type        = "gp3"
  storage_encrypted   = true

  parameter_group_name   = aws_db_parameter_group.orders_pg16.name
  vpc_security_group_ids = [aws_security_group.orders_db.id]

  performance_insights_enabled = true
  monitoring_interval          = 60
  monitoring_role_arn          = var.rds_monitoring_role_arn
  auto_minor_version_upgrade   = true
  skip_final_snapshot          = true

  tags = {
    Environment = "prod"
    Service     = "orders"
    ManagedBy   = "terraform"
  }
}

# Private DNS for the database endpoints (zone in network.tf).
resource "aws_route53_record" "orders_rw" {
  zone_id = aws_route53_zone.internal.zone_id
  name    = "orders-db.acme.internal"
  type    = "CNAME"
  ttl     = 60
  records = [aws_db_instance.orders_primary.address]
}

resource "aws_route53_record" "orders_ro_a" {
  zone_id        = aws_route53_zone.internal.zone_id
  name           = "orders-ro.acme.internal"
  type           = "CNAME"
  ttl            = 60
  set_identifier = "replica-1"
  records        = [aws_db_instance.orders_replica_a.address]

  weighted_routing_policy {
    weight = 50
  }
}

resource "aws_route53_record" "orders_ro_b" {
  zone_id        = aws_route53_zone.internal.zone_id
  name           = "orders-ro.acme.internal"
  type           = "CNAME"
  ttl            = 60
  set_identifier = "replica-2"
  records        = [aws_db_instance.orders_replica_b.address]

  weighted_routing_policy {
    weight = 50
  }
}
