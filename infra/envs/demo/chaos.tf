# ---------------------------------------------------------------------------
# AZ outage drill (Day 11 Task 1): AWS FIS templates, one per AZ. Test window only
# (enable_chaos); nothing runs until tests/dr/az_drill.py starts an experiment.
# ---------------------------------------------------------------------------
module "chaos" {
  source = "../../modules/chaos"
  count  = var.enable_chaos && var.enable_data ? 1 : 0

  name               = local.name
  region             = var.region
  account_id         = local.account_id
  azs                = ["ap-south-1a", "ap-south-1b"]
  public_subnet_ids  = module.network.public_subnet_ids
  private_subnet_ids = module.network.private_subnet_ids
  data_subnet_ids    = module.network.data_subnet_ids
  db_instance_arn    = "arn:aws:rds:${var.region}:${local.account_id}:db:${local.name}-pg"
}

output "fis_experiment_templates" {
  description = "FIS AZ-outage template per AZ (empty unless enable_chaos)."
  value       = try(module.chaos[0].experiment_template_ids, {})
}
