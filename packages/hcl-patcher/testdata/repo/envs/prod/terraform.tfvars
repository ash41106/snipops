# Worker pools
worker_nodes = {
  # analytics pool - Spark executors
  analytics = {
    instance_type = "m5.2xlarge" # sized for Spark
    min_size      = 2
    max_size      = 10
  }
  # ingest pool
  "ingest" = {
    instance_type = "c5.xlarge"
    min_size      = 3
    max_size      = 6
  }
}

region = "us-east-1"
