# -----------------------------------------------------------------------------
# Staging databases.
# -----------------------------------------------------------------------------

# Clone of the production orders database created for the Q3 load tests
# (see the commit "spin up loadtest-pg clone of prod for Q3 load tests").
# The tests finished weeks ago; the instance has had no client connections
# since. Kept for now "in case we need to re-run the soak test".
resource "aws_db_instance" "loadtest" {
  identifier     = "acme-staging-loadtest-pg"
  engine         = "postgres"
  engine_version = "16.4"
  instance_class = "db.r5.4xlarge"
  multi_az       = true

  allocated_storage = 2000
  storage_type      = "gp2"
  storage_encrypted = true

  db_name  = "orders"
  username = "loadtest_admin"
  # Throwaway credential for a synthetic data set; rotated by re-creating the DB.
  manage_master_user_password = true

  db_subnet_group_name   = var.db_subnet_group_name
  vpc_security_group_ids = var.db_security_group_ids

  backup_retention_period = 1
  skip_final_snapshot     = true
  deletion_protection     = false

  tags = {
    Name        = "acme-staging-loadtest-pg"
    Environment = "staging"
    Service     = "orders"
    ManagedBy   = "terraform"
  }
}

resource "aws_route53_record" "loadtest_pg" {
  zone_id = "Z0STAGING1234567"
  name    = "loadtest-pg.staging.acme.internal"
  type    = "CNAME"
  ttl     = 300
  records = [aws_db_instance.loadtest.address]
}
