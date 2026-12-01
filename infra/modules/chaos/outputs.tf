output "experiment_template_ids" {
  description = "FIS experiment template per AZ: {az => template id}."
  value       = { for az, t in aws_fis_experiment_template.az_outage : az => t.id }
}
