# -----------------------------------------------------------------------------
# Production worker fleet (consumed by workers.tf via for_each).
#
# Adding a node: add a key here, open a PR, and let terraform-ci plan it.
# Changing instance_type stops/starts the node (~2 min) - schedule it with the
# owning team.
# -----------------------------------------------------------------------------

worker_nodes = {
  # Order analytics (Spark in local mode + dbt). Sized for the holiday-season
  # backfill of 2025; the backfill finished in January and the nightly jobs
  # now fit comfortably on a fraction of the box.
  analytics = {
    instance_type     = "m5.2xlarge"
    availability_zone = "us-east-1c"
    root_volume_type  = "gp2"
    root_volume_size  = 200
    service           = "analytics"
  }

  # Event ingest API behind prod-ingest-tg. Runs hot all day; the 2026-Q1 load
  # test showed p99 latency degrading above ~85% CPU, so leave it alone.
  ingest = {
    instance_type     = "m6i.xlarge"
    availability_zone = "us-east-1a"
    root_volume_type  = "gp2"
    root_volume_size  = 100
    service           = "ingest"
  }
}
