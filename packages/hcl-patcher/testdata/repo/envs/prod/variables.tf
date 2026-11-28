variable "region" {
  type    = string
  default = "us-east-1"
}

variable "worker_nodes" {
  type = map(object({
    instance_type = string
    min_size      = number
    max_size      = number
  }))
}
