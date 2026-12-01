variable "name" {
  description = "Name prefix, e.g. surgegate-demo."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "account_id" {
  description = "AWS account ID (subnet ARNs)."
  type        = string
}

variable "azs" {
  description = "AZs, in the same order as the subnet lists."
  type        = list(string)
}

variable "public_subnet_ids" {
  description = "Public subnets, one per AZ (NAT gateway, ALB)."
  type        = list(string)
}

variable "private_subnet_ids" {
  description = "Private subnets, one per AZ (EKS nodes, Lambdas)."
  type        = list(string)
}

variable "data_subnet_ids" {
  description = "Data subnets, one per AZ (RDS, Redis)."
  type        = list(string)
}

variable "db_instance_arn" {
  description = "RDS instance to fail over (Multi-AZ)."
  type        = string
}

variable "duration" {
  description = "How long the AZ is cut (ISO 8601)."
  type        = string
  default     = "PT5M"
}

variable "tags" {
  description = "Extra tags."
  type        = map(string)
  default     = {}
}
